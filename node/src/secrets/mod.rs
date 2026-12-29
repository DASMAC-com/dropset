//! The node's secrets: the per-chain RPC and Geyser lists and the exchange
//! credentials, parsed from the text the settings loader borrows out of the
//! environment snapshot and wrapped as each value is built, so no plain copy
//! outlives the load. See `docs/node/settings.md`.
//!
//! A secret is unwrapped in exactly two files: [`mod@endpoint`], which hands
//! a URL to a client library, and `sign.rs`, which signs a request. A test
//! (`node/tests/secret_sites.rs`) fails if any other file under `node/src`
//! names the unwrap. Nothing here derives `Clone`, `PartialEq` or
//! `Serialize`, and every `Debug` prints a host or `[REDACTED]`.

pub mod endpoint;
#[cfg_attr(not(test), expect(dead_code, reason = "no chain client yet"))]
pub mod failover;
#[cfg_attr(not(test), expect(dead_code, reason = "no caller outside tests yet"))]
pub mod sign;

// Unix only: it builds a value that is not UTF-8 from raw bytes.
#[cfg(all(test, unix))]
mod canary;

use std::collections::BTreeMap;
use std::fmt;
use std::net::{Ipv4Addr, Ipv6Addr};
use std::sync::Arc;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use secrecy::zeroize::Zeroizing;
use secrecy::{SecretBox, SecretSlice, SecretString};
use url::{Host, Url};

use crate::settings::{GeyserFault, SettingsError};

/// The name every RPC list's variable starts with; the chain's name in
/// capitals follows.
pub const RPC_PREFIX: &str = "DROPSET_NODE_RPC_";

/// The variable holding `chain`'s RPC list.
pub fn rpc_var(chain: &str) -> String {
    format!("{RPC_PREFIX}{}", chain.to_ascii_uppercase())
}

/// One RPC URL. It prints, by `Debug` and `Display` alike, as its host and
/// port and nothing else: never a path, a query or a user name, which is
/// where a provider puts its key. Only [`mod@endpoint`] can open it.
pub struct RpcUrl {
    url: SecretString,
    host: String,
}

impl RpcUrl {
    fn new(url: &Url) -> RpcUrl {
        RpcUrl {
            url: SecretString::from(url.as_str()),
            host: host_port(url),
        }
    }
}

impl fmt::Debug for RpcUrl {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.host)
    }
}

impl fmt::Display for RpcUrl {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.host)
    }
}

/// A URL's host, with its port when one is written.
fn host_port(url: &Url) -> String {
    let host = url.host_str().unwrap_or_default();
    match url.port() {
        Some(port) => format!("{host}:{port}"),
        None => host.to_owned(),
    }
}

/// One provider: its HTTP and websocket URLs, which fail over together.
#[derive(Debug)]
pub struct RpcEndpoint {
    pub http: RpcUrl,
    pub ws: RpcUrl,
}

/// One chain's providers in order, the first the primary. Never empty: the
/// only way to build one is a parse that found at least one entry.
#[derive(Debug)]
pub struct RpcEndpoints(Vec<RpcEndpoint>);

impl RpcEndpoints {
    pub fn iter(&self) -> impl Iterator<Item = &RpcEndpoint> {
        self.0.iter()
    }
}

/// Every chain's list of one kind, keyed by the chain's name in lower case.
#[derive(Debug)]
pub struct ChainMap<T>(BTreeMap<String, T>);

/// Every chain's RPC list.
pub type RpcMap = ChainMap<RpcEndpoints>;

/// Every chain's Geyser list.
pub type GeyserMap = ChainMap<GeyserEndpoints>;

impl<T> Default for ChainMap<T> {
    fn default() -> Self {
        ChainMap(BTreeMap::new())
    }
}

impl<T> ChainMap<T> {
    pub(crate) fn insert(&mut self, chain: String, endpoints: T) {
        self.0.insert(chain, endpoints);
    }

    /// The list for `chain` (a manifest name, such as `base`), if its
    /// variable is set.
    pub fn for_chain(&self, chain: &str) -> Option<&T> {
        self.0.get(chain)
    }

    /// Every chain and its list, in name order.
    pub fn iter(&self) -> impl Iterator<Item = (&str, &T)> {
        self.0.iter().map(|(chain, list)| (chain.as_str(), list))
    }

    /// The chains with a list, in name order.
    pub fn chains(&self) -> impl Iterator<Item = &str> {
        self.0.keys().map(String::as_str)
    }
}

/// Which side of an entry a URL is; in failover, the side a failure came
/// from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RpcSide {
    Http,
    Ws,
}

impl fmt::Display for RpcSide {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            RpcSide::Http => "HTTP",
            RpcSide::Ws => "websocket",
        })
    }
}

/// What is wrong with one entry, before it is given its variable and place.
enum Fault {
    Empty,
    NotUrl,
    Scheme,
    NoHost,
    Shape,
}

impl Fault {
    fn error(self, var: &str, entry: usize, of: usize) -> SettingsError {
        let var = var.to_owned();
        match self {
            Fault::Empty => SettingsError::RpcEmpty { var, entry, of },
            Fault::NotUrl => SettingsError::RpcNotUrl { var, entry, of },
            Fault::Scheme => SettingsError::RpcScheme { var, entry, of },
            Fault::NoHost => SettingsError::RpcNoHost { var, entry, of },
            Fault::Shape => SettingsError::RpcShape { var, entry, of },
        }
    }
}

fn trim(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_ascii_whitespace())
}

/// The hosts allowed the plain `http` and `ws` schemes.
fn is_local(host: Host<&str>) -> bool {
    match host {
        Host::Domain(name) => name == "localhost",
        Host::Ipv4(ip) => ip == Ipv4Addr::LOCALHOST,
        Host::Ipv6(ip) => ip == Ipv6Addr::LOCALHOST,
    }
}

fn parse_url(text: &str) -> Result<(RpcSide, Url), Fault> {
    if text.is_empty() {
        return Err(Fault::Shape);
    }
    let url = Url::parse(text).map_err(|error| match error {
        url::ParseError::EmptyHost => Fault::NoHost,
        _ => Fault::NotUrl,
    })?;
    if url.fragment().is_some() {
        return Err(Fault::NotUrl);
    }
    let (side, secure) = match url.scheme() {
        "https" => (RpcSide::Http, true),
        "http" => (RpcSide::Http, false),
        "wss" => (RpcSide::Ws, true),
        "ws" => (RpcSide::Ws, false),
        _ => return Err(Fault::Scheme),
    };
    let Some(host) = url.host() else {
        return Err(Fault::NoHost);
    };
    if !secure && !is_local(host) {
        return Err(Fault::Scheme);
    }
    Ok((side, url))
}

/// One entry: two URLs joined by `|`, one per side, in either order.
fn parse_entry(entry: &str) -> Result<(Url, Url), Fault> {
    if entry.is_empty() {
        return Err(Fault::Empty);
    }
    let halves: Vec<&str> = entry.split('|').map(trim).collect();
    let [a, b] = halves[..] else {
        return Err(Fault::Shape);
    };
    match (parse_url(a)?, parse_url(b)?) {
        ((RpcSide::Http, http), (RpcSide::Ws, ws)) | ((RpcSide::Ws, ws), (RpcSide::Http, http)) => {
            Ok((http, ws))
        }
        _ => Err(Fault::Shape),
    }
}

/// An RPC list: entries split on commas and trimmed, the first the primary.
/// Every bad entry is reported; no error carries any of the text.
pub(crate) fn parse_rpc(var: &str, value: &str) -> Result<RpcEndpoints, Vec<SettingsError>> {
    let entries: Vec<&str> = value.split(',').map(trim).collect();
    let of = entries.len();
    let mut parsed: Vec<(usize, Url, Url)> = Vec::new();
    let mut errors = Vec::new();
    for (i, entry) in entries.into_iter().enumerate() {
        let entry_no = i + 1;
        match parse_entry(entry) {
            Err(fault) => errors.push(fault.error(var, entry_no, of)),
            Ok((http, ws)) => {
                if let Some((first, ..)) = parsed.iter().find(|(_, h, w)| *h == http && *w == ws) {
                    errors.push(SettingsError::RpcRepeats {
                        var: var.to_owned(),
                        entry: entry_no,
                        of,
                        first: *first,
                    });
                } else {
                    parsed.push((entry_no, http, ws));
                }
            }
        }
    }
    if !errors.is_empty() {
        return Err(errors);
    }
    Ok(RpcEndpoints(
        parsed
            .iter()
            .map(|(_, http, ws)| RpcEndpoint {
                http: RpcUrl::new(http),
                ws: RpcUrl::new(ws),
            })
            .collect(),
    ))
}

/// The name every Geyser list's variable starts with; the chain's name in
/// capitals follows.
pub const GEYSER_PREFIX: &str = "DROPSET_NODE_GEYSER_";

/// The variable holding `chain`'s Geyser list.
pub fn geyser_var(chain: &str) -> String {
    format!("{GEYSER_PREFIX}{}", chain.to_ascii_uppercase())
}

/// The request headers a Geyser entry may send its token under.
pub const GEYSER_HEADERS: [&str; 2] = ["x-token", "x-api-key"];

/// One Geyser endpoint: the whole URL, its query naming the header and
/// holding the token. It prints as its host and port alone, as an
/// [`RpcUrl`] does, and only [`mod@endpoint`] can open it.
pub struct GeyserUrl {
    url: SecretString,
    /// One of [`GEYSER_HEADERS`].
    header: &'static str,
    host: String,
}

impl fmt::Debug for GeyserUrl {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.host)
    }
}

impl fmt::Display for GeyserUrl {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.host)
    }
}

/// One chain's Geyser endpoints in failover order, the first the primary.
/// Never empty, as an [`RpcEndpoints`] is never empty. A clone shares the
/// one list, so no token is ever copied.
#[derive(Clone, Debug)]
pub struct GeyserEndpoints(Arc<[GeyserUrl]>);

impl GeyserEndpoints {
    pub fn iter(&self) -> impl Iterator<Item = &GeyserUrl> {
        self.0.iter()
    }
}

/// One Geyser entry: an `https` URL (`http` on a local host) with no user
/// name and no path but `/`, whose query is exactly one pair, a known header
/// name and its token, written as is: the raw query must equal the decoded
/// pair, so a `%`, `+`, `&`, space or quote is refused rather than decoded.
fn parse_geyser_url(text: &str) -> Result<(Url, &'static str), GeyserFault> {
    if text.is_empty() {
        return Err(GeyserFault::Empty);
    }
    let url = Url::parse(text).map_err(|error| match error {
        url::ParseError::EmptyHost => GeyserFault::NoHost,
        _ => GeyserFault::NotUrl,
    })?;
    if url.fragment().is_some() {
        return Err(GeyserFault::NotUrl);
    }
    let secure = match url.scheme() {
        "https" => true,
        "http" => false,
        _ => return Err(GeyserFault::Scheme),
    };
    let Some(host) = url.host() else {
        return Err(GeyserFault::NoHost);
    };
    if !secure && !is_local(host) {
        return Err(GeyserFault::Scheme);
    }
    // The channel is given the origin alone, so nothing else may be written.
    if !url.username().is_empty() || url.password().is_some() || url.path() != "/" {
        return Err(GeyserFault::Origin);
    }
    let mut pairs = url.query_pairs();
    let header = match (pairs.next(), pairs.next()) {
        (Some((name, token)), None)
            if !token.is_empty()
                && token.bytes().all(|b| b.is_ascii_graphic())
                && url.query() == Some(format!("{name}={token}").as_str()) =>
        {
            GEYSER_HEADERS.into_iter().find(|known| *known == name)
        }
        _ => None,
    };
    let header = header.ok_or(GeyserFault::Query)?;
    Ok((url, header))
}

/// A Geyser list: entries split on commas and trimmed, the first the
/// primary. Every bad entry is reported; no error carries any of the text.
pub(crate) fn parse_geyser(var: &str, value: &str) -> Result<GeyserEndpoints, Vec<SettingsError>> {
    let entries: Vec<&str> = value.split(',').map(trim).collect();
    let of = entries.len();
    let mut parsed: Vec<(usize, Url, &'static str)> = Vec::new();
    let mut errors = Vec::new();
    for (i, entry) in entries.into_iter().enumerate() {
        let entry_no = i + 1;
        let fault = match parse_geyser_url(entry) {
            Err(fault) => fault,
            Ok((url, header)) => match parsed.iter().find(|(_, seen, _)| *seen == url) {
                Some((first, ..)) => GeyserFault::Repeats { first: *first },
                None => {
                    parsed.push((entry_no, url, header));
                    continue;
                }
            },
        };
        errors.push(SettingsError::GeyserEntry {
            var: var.to_owned(),
            entry: entry_no,
            of,
            fault,
        });
    }
    if !errors.is_empty() {
        return Err(errors);
    }
    Ok(GeyserEndpoints(
        parsed
            .iter()
            .map(|(_, url, header)| GeyserUrl {
                url: SecretString::from(url.as_str()),
                header,
                host: host_port(url),
            })
            .collect(),
    ))
}

/// Kraken's API key pair. The secret is held decoded, as the bytes the
/// signature is keyed with.
#[derive(Debug)]
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "read only by sign.rs, which has no caller yet")
)]
pub struct KrakenCredentials {
    key_id: SecretString,
    secret: SecretSlice<u8>,
}

impl KrakenCredentials {
    pub(crate) fn new(key_id: SecretString, secret: SecretSlice<u8>) -> KrakenCredentials {
        KrakenCredentials { key_id, secret }
    }
}

/// Coinbase's API key pair, Ed25519 only: the secret is the 64-byte key, a
/// 32-byte seed then the 32-byte public key.
#[derive(Debug)]
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "read only by sign.rs, which has no caller yet")
)]
pub struct CoinbaseCredentials {
    key_id: SecretString,
    secret: SecretBox<[u8; 64]>,
}

impl CoinbaseCredentials {
    pub(crate) fn new(key_id: SecretString, secret: SecretBox<[u8; 64]>) -> CoinbaseCredentials {
        CoinbaseCredentials { key_id, secret }
    }
}

/// Kraken's key id becomes a header value: printable ASCII, no spaces.
pub(crate) fn kraken_key_id(value: &str) -> Result<SecretString, Vec<SettingsError>> {
    if value.bytes().all(|b| b.is_ascii_graphic()) {
        Ok(SecretString::from(value))
    } else {
        Err(vec![SettingsError::KrakenKeyId])
    }
}

/// Standard base64 into a buffer wiped when it drops, a failed decode's
/// partly filled bytes included.
fn decode(value: &str) -> Option<Zeroizing<Vec<u8>>> {
    let mut bytes = Zeroizing::new(Vec::new());
    STANDARD.decode_vec(value, &mut bytes).ok()?;
    Some(bytes)
}

/// Kraken's secret: standard base64 decoding to at least one byte. The
/// decoded buffer is wiped once its exact-size copy is wrapped.
pub(crate) fn kraken_secret(value: &str) -> Result<SecretSlice<u8>, Vec<SettingsError>> {
    match decode(value) {
        Some(bytes) if !bytes.is_empty() => Ok(SecretSlice::from(bytes.to_vec())),
        _ => Err(vec![SettingsError::KrakenSecret]),
    }
}

/// A UUID in its hyphenated form, any case.
fn is_uuid(text: &str) -> bool {
    text.len() == 36
        && text.bytes().enumerate().all(|(i, b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_hexdigit(),
        })
}

/// Coinbase's key id: `organizations/<uuid>/apiKeys/<uuid>`, or the newer
/// bare `<uuid>`.
pub(crate) fn coinbase_key_id(value: &str) -> Result<SecretString, Vec<SettingsError>> {
    let long = value
        .strip_prefix("organizations/")
        .and_then(|rest| rest.split_once("/apiKeys/"))
        .is_some_and(|(org, key)| is_uuid(org) && is_uuid(key));
    if long || is_uuid(value) {
        Ok(SecretString::from(value))
    } else {
        Err(vec![SettingsError::CoinbaseKeyId])
    }
}

/// Coinbase's secret: standard base64 decoding to exactly 64 bytes. An EC
/// key's PEM block is not base64 and gets the same error, which says an
/// Ed25519 key is expected.
pub(crate) fn coinbase_secret(value: &str) -> Result<SecretBox<[u8; 64]>, Vec<SettingsError>> {
    SecretBox::try_init_with(|| {
        let bytes = decode(value).ok_or(())?;
        <[u8; 64]>::try_from(bytes.as_slice()).map_err(drop)
    })
    .map_err(|()| vec![SettingsError::CoinbaseSecret])
}

#[cfg(test)]
mod tests {
    use super::*;

    const VAR: &str = "DROPSET_NODE_RPC_BASE";

    fn errors(value: &str) -> Vec<String> {
        parse_rpc(VAR, value)
            .expect_err("the list is invalid")
            .iter()
            .map(ToString::to_string)
            .collect()
    }

    fn hosts(value: &str) -> Vec<String> {
        parse_rpc(VAR, value)
            .expect("the list is valid")
            .iter()
            .map(|e| format!("{}|{}", e.http, e.ws))
            .collect()
    }

    #[test]
    fn entries_keep_their_order_and_either_side_may_come_first() {
        assert_eq!(
            hosts(" https://one.example/KEY|wss://one.example/KEY , wss://ws.two.example:8443/k|https://two.example/k "),
            ["one.example|one.example", "two.example|ws.two.example:8443"]
        );
    }

    #[test]
    fn plain_schemes_are_for_local_hosts_only() {
        assert_eq!(
            hosts("http://localhost:8899|ws://127.0.0.1:8900,http://[::1]:1|ws://[::1]:2"),
            ["localhost:8899|127.0.0.1:8900", "[::1]:1|[::1]:2"]
        );
        assert_eq!(
            errors("http://rpc.example|wss://rpc.example,https://a.example|ws://127.0.0.2"),
            [
                "DROPSET_NODE_RPC_BASE: entry 1 of 2 must use https and wss",
                "DROPSET_NODE_RPC_BASE: entry 2 of 2 must use https and wss",
            ]
        );
    }

    #[test]
    fn every_bad_entry_is_reported_with_its_place() {
        assert_eq!(
            errors(
                "https://a.example|wss://a.example,,https://a.example|wss://a.example,\
                 https://a.example,https://a|https://b|wss://c,https://a.example|https://b.example,\
                 not a url|wss://a.example,https://a.example#x|wss://a.example,\
                 ftp://a.example|wss://a.example,https://|wss://a.example"
            ),
            [
                "DROPSET_NODE_RPC_BASE: entry 2 of 10 is empty",
                "DROPSET_NODE_RPC_BASE: entry 3 of 10 repeats entry 1",
                "DROPSET_NODE_RPC_BASE: entry 4 of 10 must be one HTTP URL and one websocket URL joined by |",
                "DROPSET_NODE_RPC_BASE: entry 5 of 10 must be one HTTP URL and one websocket URL joined by |",
                "DROPSET_NODE_RPC_BASE: entry 6 of 10 must be one HTTP URL and one websocket URL joined by |",
                "DROPSET_NODE_RPC_BASE: entry 7 of 10 is not a URL",
                "DROPSET_NODE_RPC_BASE: entry 8 of 10 is not a URL",
                "DROPSET_NODE_RPC_BASE: entry 9 of 10 must use https and wss",
                "DROPSET_NODE_RPC_BASE: entry 10 of 10 has no host",
            ]
        );
    }

    #[test]
    fn a_url_prints_as_its_host_only() {
        let list = parse_rpc(
            VAR,
            "https://user:pw@one.example:444/KEY?q=KEY|wss://one.example/KEY",
        )
        .expect("valid");
        let endpoint = list.iter().next().expect("one entry");
        assert_eq!(endpoint.http.to_string(), "one.example:444");
        assert_eq!(
            format!("{endpoint:?}"),
            "RpcEndpoint { http: one.example:444, ws: one.example }"
        );
    }

    const GEYSER: &str = "DROPSET_NODE_GEYSER_SOLANA";

    fn geyser(value: &str) -> Result<Vec<String>, Vec<String>> {
        match parse_geyser(GEYSER, value) {
            Ok(list) => Ok(list
                .iter()
                .map(|url| format!("{url} {}", url.header))
                .collect()),
            Err(errors) => Err(errors.iter().map(ToString::to_string).collect()),
        }
    }

    #[test]
    fn a_geyser_list_keeps_its_order_and_each_entry_header() {
        assert_eq!(
            geyser("https://ewr.example/?x-token=KEY"),
            Ok(vec!["ewr.example x-token".to_owned()])
        );
        assert_eq!(
            geyser(" https://ewr.example/?x-token=KEY , https://fra.example:2053/?x-api-key=K2 "),
            Ok(vec![
                "ewr.example x-token".to_owned(),
                "fra.example:2053 x-api-key".to_owned(),
            ])
        );
        assert_eq!(
            geyser("http://localhost:10000/?x-token=K,http://[::1]:1/?x-token=K"),
            Ok(vec![
                "localhost:10000 x-token".to_owned(),
                "[::1]:1 x-token".to_owned(),
            ])
        );
    }

    #[test]
    fn every_bad_geyser_entry_is_reported_with_its_place() {
        let line = |n: usize, what: &str| format!("{GEYSER}: entry {n} of 21 {what}");
        let query = "must end in one query pair, x-token=<token> or x-api-key=<token>";
        let origin = "must be a host with no user name or path";
        assert_eq!(
            geyser(
                "https://a.example/?x-token=K,,http://a.example/?x-token=K,\
                 https://a.example/?authorization=K,https://a.example/?x-token=,\
                 https://a.example/,https://a.example/?x-token=K&x-api-key=K,\
                 https://a.example/?x-token=K,wss://a.example/?x-token=K,\
                 https:///?x-token=K,https://a.example/?x-token=a%20b,\
                 https://a.example/?x-token=a+b,https://a.example/?x-token=%41,\
                 https://a.example/?x-token=K&,https://a.example/?&x-token=K,\
                 https://u:pw@a.example/?x-token=K,https://u@a.example/?x-token=K,\
                 https://a.example/p?x-token=K,not a url,\
                 https://a.example/?x-token=K#f,https://a.example/?X-Token=K"
            ),
            Err(vec![
                line(2, "is empty"),
                line(3, "must use https"),
                line(4, query),
                line(5, query),
                line(6, query),
                line(7, query),
                line(8, "repeats entry 1"),
                line(9, "must use https"),
                line(10, "has no host"),
                line(11, query),
                line(12, query),
                line(13, query),
                line(14, query),
                line(15, query),
                line(16, origin),
                line(17, origin),
                line(18, origin),
                line(19, "is not a URL"),
                line(20, "is not a URL"),
                line(21, query),
            ])
        );
    }

    #[test]
    fn a_geyser_url_prints_as_its_host_only() {
        let list = parse_geyser(GEYSER, "https://ewr.example:443?x-token=KEY").expect("valid");
        let url = list.iter().next().expect("one entry");
        assert_eq!(url.to_string(), "ewr.example");
        assert_eq!(format!("{list:?}"), "GeyserEndpoints([ewr.example])");
    }

    #[test]
    fn kraken_halves_are_checked_by_their_own_rules() {
        assert!(kraken_key_id("Abc+/=123").is_ok());
        assert_eq!(
            kraken_key_id("a b").unwrap_err(),
            [SettingsError::KrakenKeyId]
        );
        assert!(kraken_secret("aGVsbG8=").is_ok());
        for bad in ["aGVs bG8=", "aGVsbG8", "not base64!"] {
            assert_eq!(
                kraken_secret(bad).unwrap_err(),
                [SettingsError::KrakenSecret]
            );
        }
    }

    #[test]
    fn coinbase_takes_either_key_id_and_an_ed25519_key_only() {
        let uuid = "3f9c2b71-0d4e-4a8b-9c1f-6e2d7a5b8c90";
        assert!(coinbase_key_id(uuid).is_ok());
        assert!(coinbase_key_id(&format!("organizations/{uuid}/apiKeys/{uuid}")).is_ok());
        for bad in [
            "3f9c2b71",
            &format!("organizations/{uuid}/keys/{uuid}"),
            &format!("{uuid}x"),
        ] {
            assert_eq!(
                coinbase_key_id(bad).unwrap_err(),
                [SettingsError::CoinbaseKeyId]
            );
        }
        assert!(coinbase_secret(&STANDARD.encode([7u8; 64])).is_ok());
        // An EC key's PEM shape, its label split so no scanner reads it as
        // a real key.
        let label = ["EC", "PRIVATE", "KEY"].join(" ");
        let pem = format!("-----BEGIN {label}-----\nAAAA\n-----END {label}-----");
        for bad in [STANDARD.encode([7u8; 32]), pem, "!!".to_owned()] {
            assert_eq!(
                coinbase_secret(&bad).unwrap_err(),
                [SettingsError::CoinbaseSecret]
            );
        }
    }
}
