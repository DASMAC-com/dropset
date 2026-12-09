// cspell:word Vjcm
// cspell:word feff
//! The config: one TOML file of non-secrets, always named by `--config`.
//!
//! There is no default path, and the tool writes nothing under the home
//! directory: the log goes where the file says. The file holds addresses and
//! a 1Password reference only, so nothing secret is ever in it, an argument or
//! the environment, and nothing secret can reach shell history.
//!
//! The file is read as a strict subset of TOML — `key = "string"` lines,
//! whole-line and trailing `#` comments, blank lines — and anything else is
//! refused at load rather than read some way that fails later: an unknown or
//! repeated key, a missing required one, a value that is not a plain string.
//! A rejected value is never echoed, since a pasted secret is the one wrong
//! input whose text must not reach the terminal.

use crate::cluster::{is_loopback, Cluster};
use crate::keys::parse_address;
use crate::mainnet_rpc::REFERENCE_PREFIX;
use anyhow::{bail, Context, Result};
use solana_pubkey::Pubkey;
use std::path::{Path, PathBuf};

/// Every key the file may set, in the order the docs list them.
pub const KEYS: [&str; 11] = [
    "cluster",
    "rpc_url",
    "op_account",
    "base_mint",
    "quote_mint",
    "admin",
    "upgrade_auth",
    "leader",
    "quote",
    "ssh_sock",
    "log",
];

/// A loaded, checked config.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Config {
    pub cluster: Cluster,
    /// The unresolved `rpc_url`: a 1Password reference on mainnet, a loopback
    /// URL otherwise. Never printed; [`crate::mainnet_rpc::resolve`] reads it.
    pub rpc_url: String,
    /// The 1Password account the reference resolves in.
    pub op_account: Option<String>,
    pub base_mint: Pubkey,
    pub quote_mint: Pubkey,
    pub admin: Pubkey,
    /// The program's upgrade authority: `admin` unless overridden.
    pub upgrade_auth: Pubkey,
    pub leader: Pubkey,
    pub quote: Pubkey,
    /// The SSH agent socket; `None` is the usual discovery.
    pub ssh_sock: Option<PathBuf>,
    /// The append-only log of every send.
    pub log: PathBuf,
}

impl Config {
    /// Read and check the file at `path`.
    pub fn load(path: &Path) -> Result<Self> {
        let text = std::fs::read_to_string(path)
            .with_context(|| format!("read the config {}", path.display()))?;
        Self::parse(&text).with_context(|| format!("the config {}", path.display()))
    }

    /// Parse and check the file's text.
    pub fn parse(text: &str) -> Result<Self> {
        let pairs = parse_pairs(text)?;
        let get = |key: &str| {
            pairs
                .iter()
                .find(|(k, _)| k == key)
                .map(|(_, v)| v.as_str())
        };
        let need = |key: &str| get(key).with_context(|| format!("`{key}` is required"));
        let cluster = Cluster::parse(need("cluster")?)?;
        let rpc_url = need("rpc_url")?.to_string();
        let op_account = get("op_account").map(str::to_string);
        match cluster {
            Cluster::Mainnet if !rpc_url.starts_with(REFERENCE_PREFIX) => bail!(
                "rpc_url on mainnet must be a 1Password reference (op://<vault>/<item>/<field>) \
                 — a literal is refused, and not printed"
            ),
            Cluster::Mainnet if op_account.is_none() => {
                bail!("`op_account` is required on mainnet: the account the reference resolves in")
            }
            Cluster::Rehearsal | Cluster::Localnet if !is_loopback(&rpc_url) => bail!(
                "rpc_url on {} must be a loopback URL (http://127.0.0.1:<port> or localhost) \
                 — anything else is refused, and not printed",
                cluster.label()
            ),
            _ => {}
        }
        let address = |key: &str| -> Result<Pubkey> { parse_address(need(key)?, key) };
        let base_mint = address("base_mint")?;
        let quote_mint = address("quote_mint")?;
        if base_mint == quote_mint {
            bail!("base_mint and quote_mint are the same mint");
        }
        let admin = address("admin")?;
        let leader = address("leader")?;
        let quote = address("quote")?;
        let upgrade_auth = match get("upgrade_auth") {
            Some(value) => parse_address(value, "upgrade_auth")?,
            None => admin,
        };
        let mut roles = vec![("admin", admin), ("leader", leader), ("quote", quote)];
        if upgrade_auth != admin {
            roles.push(("upgrade_auth", upgrade_auth));
        }
        for (i, (a, ka)) in roles.iter().enumerate() {
            if let Some((b, _)) = roles[i + 1..].iter().find(|(_, kb)| kb == ka) {
                bail!("{a} and {b} share one address — each role is its own key");
            }
        }
        Ok(Self {
            cluster,
            rpc_url,
            op_account,
            base_mint,
            quote_mint,
            admin,
            upgrade_auth,
            leader,
            quote,
            ssh_sock: get("ssh_sock").map(PathBuf::from),
            log: PathBuf::from(need("log")?),
        })
    }

    /// The market the config names: the PDA of its two mints, under the
    /// cluster's program id.
    pub fn market(&self) -> Pubkey {
        dropset_sdk::cluster::market_pda(
            &self.cluster.program_id(),
            &self.base_mint,
            &self.quote_mint,
        )
        .0
    }
}

/// The file's `key = "value"` pairs, in order.
fn parse_pairs(text: &str) -> Result<Vec<(String, String)>> {
    let mut pairs: Vec<(String, String)> = Vec::new();
    for (n, line) in text.lines().enumerate() {
        let n = n + 1;
        let line = line.trim_start_matches('\u{feff}').trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let Some((key, rest)) = line.split_once('=') else {
            bail!("line {n}: expected key = \"value\"");
        };
        let key = key.trim();
        if !KEYS.contains(&key) {
            // Named only when it is shaped like a key: the text before a
            // stray `=` could be the body of a pasted base64 secret.
            if !key.is_empty() && key.bytes().all(|b| b.is_ascii_lowercase() || b == b'_') {
                bail!(
                    "line {n}: unknown key `{key}` — expected one of {}",
                    KEYS.join(", ")
                );
            }
            bail!("line {n}: expected key = \"value\" with a known key");
        }
        if pairs.iter().any(|(k, _)| k == key) {
            bail!("line {n}: `{key}` is set twice");
        }
        let value = string_value(rest.trim())
            .with_context(|| format!("line {n}: `{key}` must be one plain \"string\""))?;
        if value.trim().is_empty() {
            bail!("line {n}: `{key}` is empty — leave an optional key out instead");
        }
        pairs.push((key.to_string(), value.to_string()));
    }
    Ok(pairs)
}

/// A TOML basic string with no escapes, then nothing or a `#` comment.
fn string_value(raw: &str) -> Result<&str> {
    let Some(body) = raw.strip_prefix('"') else {
        bail!("not a quoted string");
    };
    let Some(end) = body.find('"') else {
        bail!("unterminated string");
    };
    let (value, tail) = (&body[..end], body[end + 1..].trim());
    if value.contains('\\') {
        bail!("escapes are not read");
    }
    // TOML forbids control characters in a basic string.
    if value.chars().any(char::is_control) {
        bail!("a control character in the string");
    }
    if !(tail.is_empty() || tail.starts_with('#')) {
        bail!("text after the string");
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key() -> String {
        Pubkey::new_unique().to_string()
    }

    /// A localnet config with the given overrides; `None` drops the key.
    fn text(overrides: &[(&str, Option<&str>)]) -> String {
        let base = [
            ("cluster", "localnet".to_string()),
            ("rpc_url", "http://127.0.0.1:8899".to_string()),
            ("base_mint", key()),
            ("quote_mint", key()),
            ("admin", key()),
            ("leader", key()),
            ("quote", key()),
            ("log", "/tmp/admin.log".to_string()),
        ];
        let mut out = String::from("# test config\n\n");
        let mut seen = Vec::new();
        for (k, v) in base {
            seen.push(k);
            match overrides.iter().find(|(o, _)| *o == k) {
                Some((_, None)) => {}
                Some((_, Some(v))) => out.push_str(&format!("{k} = \"{v}\"\n")),
                None => out.push_str(&format!("{k} = \"{v}\"  # set\n")),
            }
        }
        for (k, v) in overrides.iter().filter(|(k, _)| !seen.contains(k)) {
            if let Some(v) = v {
                out.push_str(&format!("{k} = \"{v}\"\n"));
            }
        }
        out
    }

    fn err(overrides: &[(&str, Option<&str>)]) -> String {
        format!("{:#}", Config::parse(&text(overrides)).unwrap_err())
    }

    #[test]
    fn a_localnet_config_loads_with_defaults() {
        let config = Config::parse(&text(&[])).unwrap();
        assert_eq!(config.cluster, Cluster::Localnet);
        assert_eq!(config.upgrade_auth, config.admin);
        assert_eq!(config.ssh_sock, None);
        assert_eq!(config.op_account, None);
        assert_eq!(
            config.market(),
            dropset_sdk::cluster::market_pda(
                &dropset_sdk::DROPSET_ID,
                &config.base_mint,
                &config.quote_mint
            )
            .0
        );
    }

    #[test]
    fn mainnet_takes_only_a_reference_and_needs_its_account() {
        let reference = "op://Vault/Item/url";
        let ok = Config::parse(&text(&[
            ("cluster", Some("mainnet")),
            ("rpc_url", Some(reference)),
            ("op_account", Some("acct")),
        ]))
        .unwrap();
        assert_eq!(
            ok.cluster.program_id(),
            dropset_sdk::cluster::DROPSET_MAINNET_ID
        );
        let literal = "https://rpc.example.com/?api-key=SUPERSECRET";
        let e = err(&[("cluster", Some("mainnet")), ("rpc_url", Some(literal))]);
        assert!(
            e.contains("1Password reference") && !e.contains("SUPERSECRET"),
            "{e}"
        );
        let e = err(&[("cluster", Some("mainnet")), ("rpc_url", Some(reference))]);
        assert!(e.contains("op_account"), "{e}");
    }

    #[test]
    fn rehearsal_and_localnet_take_only_a_loopback_url() {
        for cluster in ["rehearsal", "localnet"] {
            for url in ["https://rpc.example.com/SUPERSECRET", "op://Vault/Item/url"] {
                let e = err(&[("cluster", Some(cluster)), ("rpc_url", Some(url))]);
                assert!(e.contains("loopback") && !e.contains("SUPERSECRET"), "{e}");
            }
        }
    }

    #[test]
    fn two_roles_sharing_an_address_are_refused() {
        let shared = key();
        let e = err(&[("leader", Some(&shared)), ("quote", Some(&shared))]);
        assert!(e.contains("leader and quote share one address"), "{e}");
        let e = err(&[("upgrade_auth", Some(&shared)), ("quote", Some(&shared))]);
        assert!(e.contains("share one address"), "{e}");
        let mint = key();
        let e = err(&[("base_mint", Some(&mint)), ("quote_mint", Some(&mint))]);
        assert!(e.contains("same mint"), "{e}");
    }

    #[test]
    fn a_missing_unknown_repeated_or_malformed_key_is_refused() {
        assert!(err(&[("log", None)]).contains("`log` is required"));
        assert!(err(&[("program_id", Some("x"))]).contains("unknown key `program_id`"));
        let twice = format!("{}cluster = \"localnet\"\n", text(&[]));
        let e = format!("{:#}", Config::parse(&twice).unwrap_err());
        assert!(e.contains("set twice"), "{e}");
        for bad in [
            "cluster = localnet",
            "cluster = \"localnet\" x",
            "cluster = \"a\\nb\"",
        ] {
            let body = text(&[("cluster", None)]) + bad + "\n";
            let e = format!("{:#}", Config::parse(&body).unwrap_err());
            assert!(e.contains("plain \"string\""), "{bad}: {e}");
        }
    }

    #[test]
    fn a_control_character_or_a_blank_value_is_refused_and_a_bom_is_read() {
        let body = text(&[("cluster", None)]) + "cluster = \"local\tnet\"\n";
        let e = format!("{:#}", Config::parse(&body).unwrap_err());
        assert!(e.contains("control character"), "{e}");
        assert!(err(&[("log", Some("  "))]).contains("is empty"));
        let bom = format!("\u{feff}{}", text(&[]));
        assert!(Config::parse(&bom).is_ok());
    }

    #[test]
    fn a_rejected_cluster_value_is_not_echoed() {
        let e = err(&[("cluster", Some("SUPERSECRET"))]);
        assert!(
            e.contains("expected mainnet") && !e.contains("SUPERSECRET"),
            "{e}"
        );
    }

    #[test]
    fn a_value_that_is_not_an_address_is_refused_without_its_text() {
        let secret = bs58::encode([7u8; 64]).into_string();
        let e = err(&[("leader", Some(&secret))]);
        assert!(e.contains("leader") && !e.contains(&secret), "{e}");
        // A pasted base64 secret splits at its `=` padding; its body is not named.
        let e = format!("{:#}", Config::parse("c2VjcmV0Ym9keQ==").unwrap_err());
        assert!(!e.contains("c2VjcmV0Ym9keQ"), "{e}");
    }
}
