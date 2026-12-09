//! Which chain a command drives, the genesis check that ratifies it, and the
//! redaction that keeps the RPC URL out of every line the tool prints.
//!
//! The cluster is declared in the config ([`crate::config`]) and checked
//! against the chain twice: once at launch, before any plan, and again after
//! the typed `yes`, before anything is signed. The genesis hash is the
//! chain's permanent identity, so the check sees through what a URL cannot —
//! a loopback port tunnelled to mainnet included.
//!
//! - `mainnet` requires the mainnet genesis hash.
//! - `rehearsal` (cloned mainnet state under the mainnet program id) and
//!   `localnet` (the localnet program id) require a loopback URL — enforced
//!   by the config — and refuse the mainnet genesis hash.

use anyhow::{anyhow, bail, Result};
use dropset_sdk::cluster::Deployment;
use solana_pubkey::Pubkey;
use std::sync::OnceLock;

/// Solana mainnet-beta's genesis hash — the chain's permanent identity.
/// Verified against `api.mainnet-beta.solana.com`'s `getGenesisHash` rather
/// than copied from memory.
pub const MAINNET_GENESIS_HASH: &str = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d";

/// The chain a config targets.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Cluster {
    /// Solana mainnet-beta. Real funds, nothing reversible.
    Mainnet,
    /// A local validator loaded with cloned mainnet state, under the mainnet
    /// program id: the upgrade ceremony's dress rehearsal.
    Rehearsal,
    /// A local validator under the localnet program id.
    Localnet,
}

impl Cluster {
    /// Parse the config's `cluster` value.
    pub fn parse(s: &str) -> Result<Self> {
        match s {
            "mainnet" => Ok(Self::Mainnet),
            "rehearsal" => Ok(Self::Rehearsal),
            "localnet" => Ok(Self::Localnet),
            _ => bail!("cluster: expected mainnet, rehearsal or localnet (value not shown)"),
        }
    }

    /// The name the config spells, for plans and log lines.
    pub fn label(self) -> &'static str {
        match self {
            Self::Mainnet => "mainnet",
            Self::Rehearsal => "rehearsal",
            Self::Localnet => "localnet",
        }
    }

    /// The SDK deployment whose program id this cluster runs. A rehearsal is
    /// cloned mainnet state, so it runs the mainnet id.
    pub fn deployment(self) -> Deployment {
        match self {
            Self::Mainnet | Self::Rehearsal => Deployment::Mainnet,
            Self::Localnet => Deployment::Localnet,
        }
    }

    /// The program id: from the SDK's deployment, never from the config.
    pub fn program_id(self) -> Pubkey {
        self.deployment().program_id()
    }

    /// Check the chain behind the endpoint is this cluster, from an injected
    /// `genesis` read.
    ///
    /// The read's own error is kept only when its text carries no URL: the
    /// shell's reads are already described without one ([`crate::chain`]),
    /// and this check holds that by itself, since the URL is the one value in
    /// the process most likely to embed an API key.
    pub fn check_genesis(self, genesis: impl FnOnce() -> Result<String>) -> Result<()> {
        let seen = genesis().map_err(|e| {
            let text = format!("{e:#}");
            let why = if text.contains("://") {
                "the underlying error is withheld: it can carry the endpoint URL".to_string()
            } else {
                text
            };
            anyhow!(
                "could not read the genesis hash from the {} endpoint — is it reachable? ({why})",
                self.label()
            )
        })?;
        match self {
            Self::Mainnet if seen != MAINNET_GENESIS_HASH => bail!(
                "the config says mainnet, but the endpoint's genesis is {seen}, not \
                 {MAINNET_GENESIS_HASH} — refusing before any plan"
            ),
            Self::Rehearsal | Self::Localnet if seen == MAINNET_GENESIS_HASH => bail!(
                "the config says {}, but the endpoint is MAINNET-BETA (genesis {seen}) — \
                 refusing. A tunnel or proxy on the loopback port is the usual cause.",
                self.label()
            ),
            _ => Ok(()),
        }
    }
}

/// Whether `rpc_url` is exactly `http(s)://` then `127.0.0.1` or `localhost`,
/// an optional numeric port, and nothing or a `/…` path.
///
/// An allowlist of the whole authority, not [`host_of`]: that parser is
/// best-effort, and where it and the HTTP client's URL parser disagree the
/// client wins. `http://evil.com\@127.0.0.1` reads as loopback to `host_of`
/// but the client takes `\` for `/` and connects to `evil.com`. Any userinfo,
/// backslash, query or other punctuation in the authority refuses here.
pub fn is_loopback(rpc_url: &str) -> bool {
    let Some(rest) = rpc_url
        .strip_prefix("http://")
        .or_else(|| rpc_url.strip_prefix("https://"))
    else {
        return false;
    };
    let authority = rest.split_once('/').map_or(rest, |(a, _)| a);
    let (host, port) = authority.split_once(':').unwrap_or((authority, "1"));
    (host.eq_ignore_ascii_case("127.0.0.1") || host.eq_ignore_ascii_case("localhost"))
        && !port.is_empty()
        && port.bytes().all(|b| b.is_ascii_digit())
}

/// Best-effort, dependency-free host extraction from a
/// `scheme://[user@]host[:port][/…]` URL, lowercased. `None` when no host is
/// present.
pub fn host_of(rpc_url: &str) -> Option<String> {
    let after_scheme = rpc_url.split_once("://").map_or(rpc_url, |(_, rest)| rest);
    let authority = after_scheme.split(['/', '?', '#']).next().unwrap_or("");
    let host_port = authority.rsplit_once('@').map_or(authority, |(_, h)| h);
    let host = match host_port.strip_prefix('[') {
        Some(rest) => rest.split_once(']').map_or(rest, |(h, _)| h),
        None => host_port.split_once(':').map_or(host_port, |(h, _)| h),
    };
    (!host.is_empty()).then(|| host.to_ascii_lowercase())
}

/// The run's endpoint once resolved, for [`redact`].
static SESSION_RPC_URL: OnceLock<String> = OnceLock::new();

/// Register `rpc_url` as the endpoint [`redact`] strips. A run has one
/// endpoint, so a repeat of the same URL is a no-op and a different second one
/// fails closed (redaction covers only the first). The panic names no URL.
pub fn register_rpc_url(rpc_url: &str) {
    if let Err(second) = SESSION_RPC_URL.set(rpc_url.to_string()) {
        check_same_endpoint(SESSION_RPC_URL.get().map(String::as_str), &second);
    }
}

fn check_same_endpoint(registered: Option<&str>, second: &str) {
    assert!(
        registered == Some(second),
        "a second, different RPC endpoint was registered — a run has one endpoint, and \
         redaction covers only the first (neither URL is printed)"
    );
}

/// `text` with the run's endpoint reduced to its host — the one redaction
/// every line the tool prints passes through. Before an endpoint is
/// registered this is the identity.
pub fn redact(text: &str) -> String {
    match SESSION_RPC_URL.get() {
        Some(rpc_url) => redact_with(text, rpc_url),
        None => text.to_string(),
    }
}

/// The two-pass strip of one endpoint.
///
/// Two passes, because a client may reformat the URL it prints (a trailing
/// slash added, a scheme swapped to `wss://`): every URL in `text` whose
/// [`host_of`] is the endpoint's host is rewritten to `scheme://host`, then
/// any remaining copy of the endpoint's secret-bearing parts — userinfo,
/// path, query, fragment — is replaced outright.
pub fn redact_with(text: &str, rpc_url: &str) -> String {
    let Some(host) = host_of(rpc_url) else {
        return text.to_string();
    };
    let after_scheme = rpc_url.split_once("://").map_or(rpc_url, |(_, rest)| rest);
    let bare = !after_scheme.contains('@')
        && after_scheme
            .find(['/', '?', '#'])
            .is_none_or(|i| &after_scheme[i..] == "/");
    if bare {
        return text.to_string();
    }
    let mut out = rewrite_urls(text, &host);
    for secret in secret_parts(rpc_url) {
        out = out.replace(&secret, "…");
    }
    out
}

/// Every part of `rpc_url` beyond its scheme, host and port that is long
/// enough to be a key, longest first so a whole part goes before its pieces.
fn secret_parts(rpc_url: &str) -> Vec<String> {
    let after_scheme = rpc_url.split_once("://").map_or(rpc_url, |(_, rest)| rest);
    let end = after_scheme
        .find(['/', '?', '#'])
        .unwrap_or(after_scheme.len());
    let (authority, rest) = after_scheme.split_at(end);
    let (before_fragment, fragment) = rest.split_once('#').unwrap_or((rest, ""));
    let (path, query) = before_fragment
        .split_once('?')
        .unwrap_or((before_fragment, ""));
    let mut parts: Vec<&str> = vec![rest, path.trim_matches('/'), query, fragment];
    if let Some((userinfo, _)) = authority.rsplit_once('@') {
        parts.push(userinfo);
        parts.extend(userinfo.split(':'));
    }
    parts.extend(path.split('/'));
    parts.extend(
        query
            .split('&')
            .filter_map(|pair| pair.split_once('=').map(|(_, v)| v)),
    );
    let mut secrets: Vec<String> = parts
        .into_iter()
        .filter(|p| p.len() >= MIN_SECRET_LEN)
        .map(str::to_string)
        .collect();
    secrets.sort_by_key(|s| std::cmp::Reverse(s.len()));
    secrets.dedup();
    secrets
}

/// The shortest part [`secret_parts`] strips — shorter is a route like `/v1`,
/// not a key, and replacing it would mangle unrelated text.
const MIN_SECRET_LEN: usize = 8;

/// `text` with every URL on `host` cut down to `scheme://host`, keeping a
/// `/…` marker where something followed the host.
fn rewrite_urls(text: &str, host: &str) -> String {
    let is_scheme_char = |c: char| c.is_ascii_alphanumeric() || "+.-".contains(c);
    let ends_url = |c: char| c.is_whitespace() || "()<>\"'`,".contains(c);
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(sep) = rest.find("://") {
        let start = rest[..sep]
            .char_indices()
            .rev()
            .find(|&(_, c)| !is_scheme_char(c))
            .map_or(0, |(i, c)| i + c.len_utf8());
        let tail = &rest[sep + 3..];
        let len = tail.find(ends_url).unwrap_or(tail.len());
        let url = &rest[start..sep + 3 + len];
        out.push_str(&rest[..start]);
        if host_of(url).as_deref() == Some(host) {
            out.push_str(&rest[start..sep + 3]);
            out.push_str(host);
            if tail[..len].contains(['/', '?', '#', '@']) {
                out.push_str("/…");
            }
        } else {
            out.push_str(url);
        }
        rest = &rest[sep + 3 + len..];
    }
    out.push_str(rest);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    const LOCAL_GENESIS: &str = "SomeFreshTestValidatorGenesis1111111111111";

    fn check(cluster: Cluster, genesis: &str) -> Result<()> {
        cluster.check_genesis(|| Ok(genesis.to_string()))
    }

    #[test]
    fn each_cluster_parses_and_maps_to_its_program_id() {
        use dropset_sdk::cluster::DROPSET_MAINNET_ID;
        assert_eq!(Cluster::parse("mainnet").unwrap(), Cluster::Mainnet);
        assert_eq!(
            Cluster::parse("rehearsal").unwrap().program_id(),
            DROPSET_MAINNET_ID
        );
        assert_eq!(
            Cluster::parse("localnet").unwrap().program_id(),
            dropset_sdk::DROPSET_ID
        );
        for bad in ["", "devnet", "mainnet-beta", "Mainnet"] {
            assert!(Cluster::parse(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn mainnet_requires_the_mainnet_genesis() {
        assert!(check(Cluster::Mainnet, MAINNET_GENESIS_HASH).is_ok());
        let err = format!("{:#}", check(Cluster::Mainnet, LOCAL_GENESIS).unwrap_err());
        assert!(err.contains("config says mainnet"), "{err}");
    }

    #[test]
    fn rehearsal_and_localnet_refuse_the_mainnet_genesis() {
        for cluster in [Cluster::Rehearsal, Cluster::Localnet] {
            assert!(check(cluster, LOCAL_GENESIS).is_ok());
            let err = format!("{:#}", check(cluster, MAINNET_GENESIS_HASH).unwrap_err());
            assert!(err.contains("MAINNET-BETA"), "{err}");
        }
    }

    #[test]
    fn an_unread_genesis_refuses_without_the_source_error() {
        let err = Cluster::Mainnet
            .check_genesis(|| Err(anyhow!("http://x/?api-key=SUPERSECRET")))
            .unwrap_err();
        assert!(!format!("{err:#}").contains("SUPERSECRET"), "{err:#}");
    }

    #[test]
    fn mainnet_genesis_hash_is_a_plausible_base58_hash() {
        assert_eq!(MAINNET_GENESIS_HASH.len(), 44);
        assert!(!MAINNET_GENESIS_HASH.contains(['0', 'O', 'I', 'l']));
    }

    #[test]
    fn loopback_admits_only_a_plain_local_authority() {
        for ok in [
            "http://127.0.0.1:8899",
            "http://LOCALHOST:8899/",
            "https://localhost",
        ] {
            assert!(is_loopback(ok), "{ok}");
        }
        for bad in [
            "https://api.mainnet-beta.solana.com",
            "http://127.0.0.1.evil.com/",
            "https://127.0.0.1@evil.com/",
            "http://[::1]:8899",
            "http://0.0.0.0:8899",
            "http://evil.com\\@127.0.0.1:8899",
            "http:evil.com/://127.0.0.1",
            "http://evil@127.0.0.1:8899",
            "http://127.0.0.1:/",
            "http://127.0.0.1?x",
            "127.0.0.1:8899",
        ] {
            assert!(!is_loopback(bad), "{bad}");
        }
    }

    const KEY: &str = "SUPERSECRET0123";

    #[test]
    fn an_rpc_error_from_a_keyed_url_renders_only_its_host() {
        // A real client error: the leak is in the HTTP layer's formatting.
        let keyed = format!("http://127.0.0.1:1/?api-key={KEY}");
        let err = crate::chain::rpc(&keyed).get_genesis_hash().unwrap_err();
        let forms = [
            format!("{err}"),
            format!("{err:?}"),
            format!("{:#}", anyhow!(err)),
        ];
        assert!(forms.iter().any(|f| f.contains(KEY)), "{forms:?}");
        for rendered in forms {
            let redacted = redact_with(&rendered, &keyed);
            assert!(!redacted.contains(KEY), "leaked the key: {redacted}");
            assert!(
                !redacted.contains("api-key"),
                "leaked the query: {redacted}"
            );
        }
    }

    #[test]
    fn redaction_keeps_the_host_and_strips_every_keyed_part() {
        let cases = [
            (
                format!("https://rpc.example.com/?api-key={KEY}"),
                "https://rpc.example.com/…",
            ),
            (
                format!("https://rpc.example.com/{KEY}/"),
                "https://rpc.example.com/…",
            ),
            (
                format!("https://user:{KEY}@rpc.example.com"),
                "https://rpc.example.com/…",
            ),
        ];
        for (url, host_only) in cases {
            let reformatted = url.replace("https://", "wss://");
            for text in [
                format!("error sending request for url ({url}): refused"),
                format!("logs_subscribe {reformatted}: closed"),
                format!("stray {KEY} in a body"),
            ] {
                assert!(!redact_with(&text, &url).contains(KEY), "{url}");
            }
            let redacted = redact_with(&format!("url ({url}) failed"), &url);
            assert_eq!(redacted, format!("url ({host_only}) failed"));
        }
    }

    #[test]
    fn a_different_second_endpoint_fails_closed_without_naming_either() {
        let keyed = format!("https://rpc.example.com/?api-key={KEY}");
        check_same_endpoint(Some(&keyed), &keyed);
        let other = "https://other.example.com/?api-key=SUPERSECRET9876";
        let panic = std::panic::catch_unwind(|| check_same_endpoint(Some(&keyed), other))
            .expect_err("a different second endpoint must not pass silently");
        let message = panic
            .downcast_ref::<&str>()
            .map(|s| s.to_string())
            .or_else(|| panic.downcast_ref::<String>().cloned())
            .unwrap_or_default();
        assert!(
            message.contains("second, different RPC endpoint"),
            "{message}"
        );
        assert!(
            !message.contains(KEY) && !message.contains("9876"),
            "{message}"
        );
    }

    #[test]
    fn redaction_leaves_a_keyless_endpoint_and_other_hosts_alone() {
        let text = "fetch http://127.0.0.1:8899/ and https://explorer.solana.com/tx/abc12345";
        assert_eq!(redact_with(text, "http://127.0.0.1:8899"), text);
        let keyed = format!("https://rpc.example.com/?api-key={KEY}");
        let other = "see https://explorer.solana.com/tx/5xY5s1Vd7z9Kq2Rp8 (ok)";
        assert_eq!(redact_with(other, &keyed), other);
    }
}
