//! Which chain the cockpit drives, and the guards that keep a real-funds
//! session from starting by accident.
//!
//! The panel began as a localnet-only tool that spawned its own
//! `solana-test-validator`, so "which cluster" was never a question — the
//! answer was always the throwaway ledger it had just created. Driving real
//! funds makes it a question, and it has to be settled before the first
//! chain call: the localnet bootstrap mints its own tokens and airdrops SOL,
//! neither of which means anything on mainnet, and the ceremony steps move
//! money.
//!
//! Two independent checks, because neither subsumes the other:
//!
//! - [`is_localnet`] classifies the **URL**. Cheap, needs no client, and
//!   available before anything is connected — but a URL only says where the
//!   socket goes. An SSH tunnel or a proxy listening on `localhost:8899` can
//!   forward to mainnet, and the URL cannot tell you that.
//! - [`Cluster::verify_genesis`] asks the **chain** what it is. Authoritative,
//!   because the genesis hash is the chain's permanent identity, but it costs
//!   a round trip and needs a reachable endpoint.
//!
//! Together the URL check picks a policy and the genesis check ratifies it,
//! which matters most in the direction that loses money: a loopback URL that
//! *looks* like a throwaway ledger while actually reaching mainnet is exactly
//! the case the cheap check waves through.
//!
//! **Be precise about where that pairing is actually implemented, because this
//! module owns the vocabulary for it and not every caller applies it.** The
//! headless teardown binary does pair them: it classifies by URL, and where
//! that classification lets it skip the interactive prompt it calls
//! [`ensure_not_mainnet`] before closing anything.
//!
//! The cockpit pairs them differently, because its policy comes from the
//! operator's declared `--cluster` rather than from the URL. A mainnet session
//! is held to [`Cluster::verify_genesis`] at launch and before every write;
//! under `--rehearsal-loopback` it inverts, admitting only a `127.0.0.1` or
//! `localhost` endpoint whose genesis is **not** mainnet-beta, so a dress
//! rehearsal drives the mainnet signer path and nothing real. A localnet
//! session cannot check at launch — its validator is still booting — so it
//! checks **lazily**:
//! [`Identity::of_local`] classifies the genesis hash on the first poll that
//! reaches a chain, and until that says [`Identity::Verified`] the cockpit refuses
//! every write. The case it closes is something other than the spawned
//! validator answering on the loopback port (a tunnel left forwarding to
//! mainnet): the spawn returns as soon as the child is launched, with no
//! readiness check, so nothing else would notice.

use crate::{agent_shell, chain, mainnet_rpc, validator};
use anyhow::{anyhow, bail, Result};
use dropset_sdk::cluster::Deployment;
use solana_client::rpc_client::RpcClient;
use solana_pubkey::Pubkey;
use std::io::{IsTerminal, Write};
use std::sync::OnceLock;

/// Solana mainnet-beta's genesis hash — the chain's permanent identity, and
/// the only cluster this crate hard-codes. Verified against
/// `api.mainnet-beta.solana.com`'s `getGenesisHash` rather than copied from
/// memory.
pub const MAINNET_GENESIS_HASH: &str = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d";

/// Environment variable holding the **1Password reference** to the mainnet
/// JSON-RPC endpoint — a pointer the binary dereferences itself, never the
/// URL (see [`crate::mainnet_rpc`] for its four treatments).
///
/// Deliberately has **no default**. A default would be an endpoint the
/// operator never chose, which is the one thing a real-funds entry point must
/// not have: the failure mode of a wrong-but-present endpoint is silent,
/// while the failure mode of an absent one is an error message at launch. The
/// public `api.mainnet-beta.solana.com` in particular is rate-limited to the
/// point of being useless for a ceremony, so defaulting to it would trade a
/// clear error for a confusing one.
pub const MAINNET_RPC_ENV: &str = "DROPSET_MAINNET_RPC_URL";

/// The chain a cockpit session drives.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Cluster {
    /// A `solana-test-validator` this process spawns and owns. Throwaway:
    /// mints are mock, SOL is airdropped, and a wipe is free.
    Localnet,
    /// Solana mainnet-beta. Real funds, real mints, nothing reversible.
    Mainnet,
}

impl Cluster {
    /// Parse the `--cluster` value with the SDK's [`Deployment`] parser, which
    /// accepts `mainnet` and `mainnet-beta` for the same chain, since both
    /// spellings are in common use and rejecting one would be a pointless trap
    /// at a confirm-gated entry point.
    pub fn parse(s: &str) -> Result<Self> {
        let deployment: Deployment = s.parse().map_err(|e| anyhow!("--cluster: {e}"))?;
        match deployment {
            Deployment::Localnet => Ok(Cluster::Localnet),
            Deployment::Mainnet => Ok(Cluster::Mainnet),
        }
    }

    /// Whether this session drives real funds.
    pub fn is_mainnet(self) -> bool {
        self == Cluster::Mainnet
    }

    /// The program deployment this cluster runs.
    pub fn deployment(self) -> Deployment {
        match self {
            Cluster::Localnet => Deployment::Localnet,
            Cluster::Mainnet => Deployment::Mainnet,
        }
    }

    /// The program id deployed on this cluster. Every PDA, owner check and
    /// instruction the cockpit builds goes through this, never through the
    /// committed `DROPSET_ID`, which is the localnet id only.
    pub fn program_id(self) -> Pubkey {
        self.deployment().program_id()
    }

    /// The cluster a headless tool targets, from the chain's `genesis` hash
    /// and whether its endpoint is `loopback`: mainnet by its hash, localnet
    /// only on a loopback endpoint (a test validator's genesis is fresh per
    /// ledger, so no hash names it). Any other chain reached over a remote
    /// endpoint — devnet, testnet — is refused: neither deployment lives
    /// there, and the localnet id's key is public, so whatever sits at that
    /// address there is anyone's program. The bound: a loopback endpoint is
    /// trusted to be a local validator, so a tunnel from loopback to devnet
    /// reads as localnet (mainnet over a tunnel is caught separately, by
    /// [`ensure_not_mainnet`]).
    pub fn of_genesis(genesis: &str, loopback: bool) -> Result<Self> {
        if genesis == MAINNET_GENESIS_HASH {
            Ok(Cluster::Mainnet)
        } else if loopback {
            Ok(Cluster::Localnet)
        } else {
            bail!(
                "genesis {genesis} is neither mainnet nor a loopback validator — there is \
                 no Dropset deployment on that chain"
            )
        }
    }

    /// Display name, for banners and log lines.
    pub fn label(self) -> &'static str {
        match self {
            Cluster::Localnet => "localnet",
            Cluster::Mainnet => "mainnet-beta",
        }
    }

    /// The JSON-RPC endpoint for this cluster.
    ///
    /// Localnet's is a constant because the process spawns that validator
    /// itself, so the URL is never operator-supplied and cannot be wrong.
    /// Mainnet's is dereferenced from the 1Password reference in
    /// [`MAINNET_RPC_ENV`] with no fallback — the agent-shell refusal first,
    /// then `op read` and `op signout` ([`crate::mainnet_rpc::resolve`]).
    /// `spends_nothing` admits the keyless public endpoint for a watch-only
    /// session, and nothing else.
    ///
    /// The resolved URL is registered for [`redact`], so every sink that
    /// renders text strips it from then on.
    pub fn rpc_url(self, spends_nothing: bool) -> Result<String> {
        let url = match self {
            Cluster::Localnet => validator::DEFAULT_RPC_URL.to_string(),
            Cluster::Mainnet => mainnet_rpc::resolve(
                &mainnet_rpc::Inputs::from_env(spends_nothing),
                agent_shell::refuse_agent_shell,
                mainnet_rpc::run_op,
                |line| eprintln!("{line}"),
            )?,
        };
        register_rpc_url(&url);
        Ok(url)
    }

    /// Confirm the endpoint really is the chain this session claims.
    ///
    /// Only meaningful for [`Cluster::Mainnet`]: a test validator mints a
    /// fresh random genesis on every spawn, so there is no localnet hash to
    /// compare against, and the localnet URL is this process's own anyway.
    /// The asymmetry is the point — see [`ensure_not_mainnet`] for the guard
    /// that runs in the other direction, which is where a URL check can be
    /// actively wrong.
    ///
    /// `rehearsal_loopback` (the `--rehearsal-loopback` flag) swaps the
    /// mainnet match for its inverse, so a dress rehearsal can drive the
    /// mainnet signer path against a local validator: see
    /// `check_rehearsal` for the whole of what it admits.
    pub fn verify_genesis(self, client: &RpcClient, rehearsal_loopback: bool) -> Result<()> {
        self.check_genesis(&client.url(), rehearsal_loopback, || {
            chain::genesis_hash(client)
        })
    }

    /// [`Cluster::verify_genesis`] over an injected `genesis` read, so every
    /// branch is testable without an endpoint.
    fn check_genesis(
        self,
        rpc_url: &str,
        rehearsal_loopback: bool,
        genesis: impl FnOnce() -> Result<String>,
    ) -> Result<()> {
        if self != Cluster::Mainnet {
            if rehearsal_loopback {
                bail!(
                    "--rehearsal-loopback is mainnet-only — localnet has no mainnet check to swap"
                );
            }
            return Ok(());
        }
        if rehearsal_loopback {
            return check_rehearsal(rpc_url, genesis);
        }
        // The source error is deliberately DROPPED rather than chained. It comes
        // from the RPC client's HTTP layer, whose `Display` may include the
        // request URL — and this endpoint is the one value in the process most
        // likely to embed an API key. `main` propagates with `?`, so anything
        // kept here is printed to stderr in full on the commonest first-run
        // failure. Fixing it by construction beats reasoning about a
        // dependency's formatting.
        let seen = genesis().map_err(|_| {
            anyhow!(
                "could not read the genesis hash from the {} endpoint — is it \
                 reachable? (the underlying error is withheld: it can carry the \
                 endpoint URL, which commonly embeds a key)",
                self.label()
            )
        })?;
        if seen != MAINNET_GENESIS_HASH {
            bail!(
                "{MAINNET_RPC_ENV} does not point at mainnet-beta: genesis {seen}, \
                 expected {MAINNET_GENESIS_HASH}. Refusing to run a mainnet session \
                 against another chain."
            );
        }
        Ok(())
    }
}

/// A rehearsal session's endpoint check: the `rpc_url` must be on `127.0.0.1`
/// or `localhost`, and the chain behind it must **not** be mainnet-beta.
///
/// The host check is the whole safety property of the flag, so it is decided
/// before any chain call and narrower than [`is_localnet`] (no `::1` or
/// `0.0.0.0`). See `is_rehearsal_loopback` for why it is not [`host_of`]. The
/// genesis read is the second half: a loopback port can still be a tunnel to
/// mainnet, and a rehearsal that reached it would be a real session nobody
/// meant to start. A failed read refuses, as the mainnet check does — and
/// drops the source error for the same reason.
fn check_rehearsal(rpc_url: &str, genesis: impl FnOnce() -> Result<String>) -> Result<()> {
    if !is_rehearsal_loopback(rpc_url) {
        bail!(
            "--rehearsal-loopback admits only an http(s)://127.0.0.1 or localhost \
             endpoint, and {MAINNET_RPC_ENV} is not one — refusing the rehearsal"
        );
    }
    let seen = genesis().map_err(|_| {
        anyhow!(
            "could not read the genesis hash from the loopback endpoint — is the validator \
             up? (the underlying error is withheld: it can carry the endpoint URL)"
        )
    })?;
    if seen == MAINNET_GENESIS_HASH {
        bail!(
            "the loopback endpoint is MAINNET-BETA (genesis {seen}) — a rehearsal never \
             signs on mainnet. A tunnel or proxy on the port is the usual cause."
        );
    }
    Ok(())
}

/// Whether `rpc_url` is exactly `http(s)://` then `127.0.0.1` or `localhost`,
/// an optional numeric port, and nothing or a `/…` path.
///
/// An allowlist of the whole authority, not [`host_of`]: that parser is
/// best-effort, and where it and the HTTP client's standard URL parser
/// disagree the client wins. `http://evil.com\@127.0.0.1` reads as loopback to `host_of`
/// but the client takes `\` for `/` and connects to `evil.com`. Any userinfo,
/// backslash, query or other punctuation in the authority refuses here.
pub(crate) fn is_rehearsal_loopback(rpc_url: &str) -> bool {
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

/// Refuse to proceed if `client` is talking to mainnet.
///
/// The guard for any path that decided it was safe **from the URL alone** and
/// so skipped an interactive confirmation. Host classification cannot see
/// through a tunnel or a local proxy, so a `localhost` endpoint forwarding to
/// mainnet passes [`is_localnet`] and then does real damage. Asking the chain
/// closes that gap.
///
/// A read failure is *not* treated as mainnet: an unreachable endpoint is the
/// ordinary state of a validator that has not finished booting, and failing
/// closed there would break every localnet run to guard a rare case. The
/// caller's own connection error is the better report.
pub fn ensure_not_mainnet(client: &RpcClient) -> Result<()> {
    match chain::genesis_hash(client) {
        Ok(seen) if seen == MAINNET_GENESIS_HASH => bail!(
            "this endpoint looks local but is MAINNET-BETA (genesis {seen}) — \
             refusing to continue. A tunnel or proxy on a loopback address is \
             the usual cause."
        ),
        _ => Ok(()),
    }
}

/// What a session knows about which chain is behind its endpoint.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Identity {
    /// Not yet established — the endpoint has not answered a genesis read.
    Unchecked,
    /// Confirmed to be the chain the session declared: a local ledger for a
    /// localnet session, mainnet-beta (verified at launch) for a mainnet one.
    Verified,
    /// A localnet session whose loopback endpoint answers as mainnet-beta.
    Mainnet,
}

impl Identity {
    /// Classify a localnet session's genesis read.
    ///
    /// Unlike [`ensure_not_mainnet`], a failed read stays
    /// [`Identity::Unchecked`] rather than passing. That function guards a
    /// one-shot path that must not fail on a booting validator; this one
    /// gates a session that will simply ask again on the next poll, so there
    /// is no reason to wave anything through.
    pub fn of_local(genesis: &Result<String>) -> Self {
        match genesis {
            Ok(seen) if seen == MAINNET_GENESIS_HASH => Identity::Mainnet,
            Ok(_) => Identity::Verified,
            Err(_) => Identity::Unchecked,
        }
    }

    /// Why writes are refused under this identity, or `None` when they may go.
    pub fn write_refusal(self) -> Option<&'static str> {
        match self {
            Identity::Verified => None,
            Identity::Unchecked => {
                Some("chain identity not yet verified — waiting for the endpoint")
            }
            Identity::Mainnet => Some(
                "the loopback endpoint is MAINNET-BETA, not the spawned validator — refusing \
                 every write (a tunnel or proxy on the port is the usual cause)",
            ),
        }
    }
}

/// Whether `rpc_url` targets a validator on **this host**.
///
/// Matches on the URL's **host component** exactly, not a substring: a remote
/// host that merely contains the loopback token
/// (`http://127.0.0.1.evil.com`, `https://127.0.0.1@evil.com`) resolves
/// off-box and must not be classified as local.
///
/// "This host" rather than "loopback" because the accepted set includes
/// `0.0.0.0`, which is the wildcard/unspecified address rather than a loopback
/// one — correct for the intent, since a test validator bound to `0.0.0.0` is
/// still this process's own, but the narrower word would be wrong.
pub fn is_localnet(rpc_url: &str) -> bool {
    matches!(
        host_of(rpc_url).as_deref(),
        Some("127.0.0.1" | "localhost" | "::1" | "0.0.0.0")
    )
}

/// Best-effort, dependency-free host extraction from a
/// `scheme://[user@]host[:port][/…]` URL, lowercased — enough to classify an
/// endpoint as loopback. `None` when no host is present.
pub fn host_of(rpc_url: &str) -> Option<String> {
    let after_scheme = rpc_url.split_once("://").map_or(rpc_url, |(_, rest)| rest);
    // The authority ends at the first '/', '?', or '#'.
    let authority = after_scheme.split(['/', '?', '#']).next().unwrap_or("");
    // Drop any `user[:pass]@` userinfo prefix.
    let host_port = authority.rsplit_once('@').map_or(authority, |(_, h)| h);
    // A bracketed IPv6 literal (`[::1]:8899`) keeps its inner colons; an
    // unbracketed host drops its `:port` suffix.
    let host = match host_port.strip_prefix('[') {
        Some(rest) => rest.split_once(']').map_or(rest, |(h, _)| h),
        None => host_port.split_once(':').map_or(host_port, |(h, _)| h),
    };
    (!host.is_empty()).then(|| host.to_ascii_lowercase())
}

/// The session's endpoint once resolved, for [`redact`]. Set once, by
/// [`Cluster::rpc_url`]; a localnet URL carries nothing to strip.
static SESSION_RPC_URL: OnceLock<String> = OnceLock::new();

/// Register `rpc_url` as the endpoint [`redact`] strips. A session has one
/// endpoint, so a repeat of the same URL is a no-op.
///
/// A **different** second URL fails closed: [`redact`] strips only the
/// registered one, so ignoring a second endpoint would let it render in full
/// with no signal. Today [`Cluster::rpc_url`] is the only caller and `main`
/// calls it once, so this cannot fire; the check keeps it that way by
/// construction. The panic message names no URL.
fn register_rpc_url(rpc_url: &str) {
    if let Err(second) = SESSION_RPC_URL.set(rpc_url.to_string()) {
        check_same_endpoint(SESSION_RPC_URL.get().map(String::as_str), &second);
    }
}

/// Refuse a second registration that differs from the `registered` one.
fn check_same_endpoint(registered: Option<&str>, second: &str) {
    assert!(
        registered == Some(second),
        "a second, different RPC endpoint was registered — a session has one endpoint, and \
         redaction covers only the first (neither URL is printed)"
    );
}

/// `text` with the session's endpoint reduced to its host — the one
/// redaction every sink that renders text goes through (the log pane and its
/// file, the vault view, the launch's error exit).
///
/// The sinks rather than the error sites, because the sites are many and the
/// leak is in a dependency's formatting: an HTTP client error commonly prints
/// the request URL, and a paid provider's URL carries its key in the path or
/// query string. Before an endpoint is registered this is the identity.
pub fn redact(text: &str) -> String {
    redact_against(text, registered_rpc_url())
}

/// The endpoint [`Cluster::rpc_url`] registered, if any — what [`redact`]
/// strips. A sink that takes its endpoint explicitly reads it here, so a test
/// can drive the sink with a keyed URL without the process-wide cell.
pub(crate) fn registered_rpc_url() -> Option<&'static str> {
    SESSION_RPC_URL.get().map(String::as_str)
}

/// [`redact`] over an explicit endpoint, `None` being the identity: the seam
/// a sink takes so its redaction is testable.
pub(crate) fn redact_against(text: &str, rpc_url: Option<&str>) -> String {
    match rpc_url {
        Some(rpc_url) => redact_with(text, rpc_url),
        None => text.to_string(),
    }
}

/// [`redact`] over an explicit `rpc_url`, so it is testable without the
/// process-wide registration.
///
/// Two passes, because a client may reformat the URL it prints (a trailing
/// slash added, a scheme swapped to `wss://`): every URL in `text` whose
/// [`host_of`] is the endpoint's host is rewritten to `scheme://host`, then
/// any remaining copy of the endpoint's secret-bearing parts — userinfo,
/// path, query, fragment — is replaced outright.
fn redact_with(text: &str, rpc_url: &str) -> String {
    let Some(host) = host_of(rpc_url) else {
        return text.to_string();
    };
    // A bare `scheme://host[:port][/]` carries nothing to strip (the localnet
    // validator, the public endpoint). Anything more — userinfo of any length
    // included — takes both passes.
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
    // A query parameter's value alone survives a client reordering the pairs.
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

/// Block on the operator typing `yes` before continuing.
///
/// Prints to stderr so a piped stdout stays clean, and requires the whole
/// word — a bare `y` is too easy to hit by reflex for a gate whose whole job
/// is to interrupt one.
pub fn confirm() -> Result<()> {
    // A gate whose whole job is to interrupt a reflex must not be satisfiable
    // without a human at a terminal. EOF already failed closed (an empty line
    // is not `yes`), but a pipe, a heredoc, or a verb typed into a terminal tab
    // by automation would all have passed — and this repo does dispatch session
    // verbs programmatically, so that is a live path rather than a theoretical
    // one. Refuse explicitly instead of reading whatever arrives.
    if !std::io::stdin().is_terminal() {
        bail!("refusing to confirm on a non-interactive stdin — run this attended");
    }
    eprint!("   Type 'yes' to continue: ");
    std::io::stderr().flush().ok();
    let mut line = String::new();
    std::io::stdin().read_line(&mut line)?;
    if line.trim() != "yes" {
        bail!("aborted");
    }
    Ok(())
}

/// Print the real-funds banner and make the operator confirm entry.
///
/// Runs before the alternate screen is entered, so the warning is in the
/// scrollback rather than painted over by the first frame.
///
/// Each key is labelled by its **role**, not by where it came from: `admin` is
/// the `--wallet` keypair — the registry's genesis admin, the program's upgrade
/// authority and the payer of every ceremony transaction — `leader` is the
/// operator-supplied vault leader that signs the vault steps, and `program` is
/// the key a first publish creates the program at. `agent` names the SSH
/// agent socket that serves them. All are confirmed along with everything
/// else; a `None` says plainly which steps will refuse.
pub fn confirm_mainnet_entry(
    rpc_url: &str,
    admin: &str,
    leader: Option<&str>,
    quote: Option<&str>,
    program: Option<&str>,
    agent: Option<&str>,
    ceremony_log: &str,
) -> Result<()> {
    let host = host_of(rpc_url).unwrap_or_else(|| "<unparsed>".to_string());
    eprintln!();
    eprintln!("  ╔══════════════════════════════════════════════════════════╗");
    eprintln!("  ║  ⚠  MAINNET-BETA — REAL FUNDS                            ║");
    eprintln!("  ╚══════════════════════════════════════════════════════════╝");
    eprintln!("   RPC host: {host}");
    eprintln!("   admin:    {admin}  (--wallet; registry admin, upgrade authority, payer)");
    match leader {
        Some(leader) => {
            eprintln!("   leader:   {leader}  (leads every roster vault)")
        }
        None => eprintln!("   leader:   (none — create-vault, deposit and withdraw will refuse)"),
    }
    match quote {
        Some(quote) => {
            eprintln!("   quote:    {quote}  (pays for and signs the ladder, re-centre and kill)")
        }
        None => eprintln!("   quote:    (none — watch-only)"),
    }
    match program {
        Some(program) => eprintln!("   program:  {program}  (--program-key; first publish)"),
        None => eprintln!("   program:  (none — a first publish will refuse; upgrades need none)"),
    }
    match agent {
        Some(agent) => {
            eprintln!("   agent:    {agent}  (signs every transaction, one prompt each)")
        }
        None => eprintln!("   agent:    (none — watch-only)"),
    }
    eprintln!("   record:   {ceremony_log}");
    eprintln!(
        "   Genesis verified as mainnet-beta. Every action in this session\n   \
         moves real money and nothing is reversible. No validator is\n   \
         spawned, nothing is built, and every ceremony step shows its plan\n   \
         under its own typed confirmation."
    );
    confirm()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_headless_tool_targets_only_mainnet_or_a_loopback_localnet() {
        assert_eq!(
            Cluster::of_genesis(MAINNET_GENESIS_HASH, false).unwrap(),
            Cluster::Mainnet
        );
        // A test validator's genesis is fresh per ledger, so loopback is
        // what identifies it.
        assert_eq!(
            Cluster::of_genesis("TestValidatorGenesis", true).unwrap(),
            Cluster::Localnet
        );
        // Devnet, testnet or any other remote chain has no deployment, and
        // the localnet id's key is public there.
        let refusal = format!(
            "{:#}",
            Cluster::of_genesis("EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG", false).unwrap_err()
        );
        assert!(refusal.contains("no Dropset deployment"), "{refusal}");
    }

    #[test]
    fn localnet_matches_loopback_host_exactly() {
        assert!(is_localnet("http://127.0.0.1:8899"));
        assert!(is_localnet("http://localhost:8899"));
        assert!(is_localnet("http://[::1]:8899"));
        assert!(is_localnet("http://0.0.0.0:8899"));
        assert!(is_localnet("https://LOCALHOST")); // case-insensitive host
    }

    #[test]
    fn localnet_rejects_loopback_token_outside_the_host() {
        // The dangerous direction: a remote host that merely contains the
        // loopback token must still be treated as non-local.
        assert!(!is_localnet("http://127.0.0.1.evil.com/"));
        assert!(!is_localnet("http://localhost.attacker.net/"));
        assert!(!is_localnet("https://127.0.0.1@evil.com/"));
        assert!(!is_localnet("http://evil.com/127.0.0.1"));
        assert!(!is_localnet("https://evil.com/?note=localhost"));
        assert!(!is_localnet("https://api.mainnet-beta.solana.com"));
    }

    #[test]
    fn cluster_parses_both_mainnet_spellings_and_rejects_junk() {
        assert_eq!(Cluster::parse("localnet").unwrap(), Cluster::Localnet);
        assert_eq!(Cluster::parse("mainnet").unwrap(), Cluster::Mainnet);
        assert_eq!(Cluster::parse("mainnet-beta").unwrap(), Cluster::Mainnet);
        assert_eq!(Cluster::parse("MAINNET").unwrap(), Cluster::Mainnet);
        assert!(Cluster::parse("").is_err());
        let err = Cluster::parse("devnet").unwrap_err().to_string();
        assert!(
            err.starts_with("--cluster: unknown cluster `devnet`"),
            "{err}"
        );
    }

    #[test]
    fn localnet_rpc_url_is_the_spawned_validator() {
        let url = Cluster::Localnet.rpc_url(false).unwrap();
        assert_eq!(url, validator::DEFAULT_RPC_URL);
        // The localnet URL is this process's own, so it must classify local —
        // the property `verify_genesis` relies on to skip its check.
        assert!(is_localnet(&url));
        // Resolving registers: every sink's redaction reads this cell, so a
        // dropped registration would render a keyed endpoint in full.
        assert_eq!(registered_rpc_url(), Some(url.as_str()));
    }

    #[test]
    fn mainnet_genesis_hash_is_a_plausible_base58_hash() {
        // Guards a truncated or line-wrapped edit of the constant rather than
        // re-asserting the value (which only the chain can confirm).
        assert_eq!(MAINNET_GENESIS_HASH.len(), 44);
        assert!(MAINNET_GENESIS_HASH
            .chars()
            .all(|c| c.is_ascii_alphanumeric()));
        assert!(!MAINNET_GENESIS_HASH.contains(['0', 'O', 'I', 'l']));
    }

    #[test]
    fn localnet_verify_genesis_needs_no_endpoint() {
        // Localnet's check is a no-op by construction, so it must not touch
        // the network: an unreachable URL still succeeds.
        let client = chain::rpc("http://127.0.0.1:1");
        assert!(Cluster::Localnet.verify_genesis(&client, false).is_ok());
    }

    const LOCAL_GENESIS: &str = "SomeFreshTestValidatorGenesis1111111111111";

    fn check(cluster: Cluster, url: &str, rehearsal: bool, genesis: &str) -> Result<()> {
        cluster.check_genesis(url, rehearsal, || Ok(genesis.to_string()))
    }

    #[test]
    fn rehearsal_admits_a_loopback_local_validator() {
        assert!(check(
            Cluster::Mainnet,
            "http://127.0.0.1:8899",
            true,
            LOCAL_GENESIS
        )
        .is_ok());
        assert!(check(
            Cluster::Mainnet,
            "http://LOCALHOST:8899/",
            true,
            LOCAL_GENESIS
        )
        .is_ok());
    }

    #[test]
    fn rehearsal_refuses_any_other_host_before_reading_the_chain() {
        let unread = || -> Result<String> { panic!("the host check must refuse first") };
        for url in [
            "https://api.mainnet-beta.solana.com",
            "http://127.0.0.1.evil.com/",
            "https://127.0.0.1@evil.com/",
            "http://[::1]:8899",
            "http://0.0.0.0:8899",
            // Shapes `host_of` reads as loopback while the HTTP client's
            // standard URL parser connects to the remote host.
            "http://evil.com\\@127.0.0.1:8899",
            "http:evil.com/://127.0.0.1",
            "http://evil@127.0.0.1:8899",
            "http://127.0.0.1:/",
            "http://127.0.0.1?x",
            "127.0.0.1:8899",
        ] {
            let err = Cluster::Mainnet
                .check_genesis(url, true, unread)
                .unwrap_err();
            let refusal = format!("{err:#}");
            assert!(refusal.contains("admits only"), "{url}: {refusal}");
        }
    }

    #[test]
    fn rehearsal_refuses_mainnet_behind_loopback_and_an_unread_genesis() {
        let url = "http://127.0.0.1:8899";
        let err = check(Cluster::Mainnet, url, true, MAINNET_GENESIS_HASH).unwrap_err();
        assert!(
            format!("{err:#}").contains("never signs on mainnet"),
            "{err:#}"
        );
        let unread = Cluster::Mainnet.check_genesis(url, true, || Err(anyhow!("refused")));
        assert!(unread.is_err());
    }

    #[test]
    fn mainnet_without_the_flag_admits_only_mainnet_beta() {
        let url = "https://rpc.example.com/";
        assert!(check(Cluster::Mainnet, url, false, MAINNET_GENESIS_HASH).is_ok());
        let err = check(Cluster::Mainnet, url, false, LOCAL_GENESIS).unwrap_err();
        assert!(
            format!("{err:#}").contains("does not point at mainnet-beta"),
            "{err:#}"
        );
        // A loopback validator is exactly what the plain check exists to refuse.
        let url = "http://127.0.0.1:8899";
        assert!(check(Cluster::Mainnet, url, false, LOCAL_GENESIS).is_err());
    }

    #[test]
    fn rehearsal_flag_is_refused_outside_mainnet() {
        let err = check(
            Cluster::Localnet,
            "http://127.0.0.1:8899",
            true,
            LOCAL_GENESIS,
        )
        .unwrap_err();
        assert!(format!("{err:#}").contains("mainnet-only"), "{err:#}");
    }

    #[test]
    fn local_identity_refuses_writes_until_a_non_mainnet_genesis_is_seen() {
        let mainnet = Identity::of_local(&Ok(MAINNET_GENESIS_HASH.to_string()));
        assert_eq!(mainnet, Identity::Mainnet);
        assert!(mainnet.write_refusal().is_some());
        // A read failure is not a pass: the session keeps asking.
        let failed = Identity::of_local(&Err(anyhow!("connection refused")));
        assert_eq!(failed, Identity::Unchecked);
        assert!(failed.write_refusal().is_some());
        let local = Identity::of_local(&Ok("SomeFreshTestValidatorGenesis1111111111111".into()));
        assert_eq!(local, Identity::Verified);
        assert_eq!(local.write_refusal(), None);
    }

    const KEY: &str = "SUPERSECRET0123";

    #[test]
    fn an_rpc_error_from_a_keyed_url_renders_only_its_host() {
        // A real client error, not a hand-built string: the leak is in the
        // HTTP layer's formatting, so the test drives it. Port 1 refuses.
        let keyed = format!("http://127.0.0.1:1/?api-key={KEY}");
        let err = chain::rpc(&keyed).get_genesis_hash().unwrap_err();
        let forms = [
            format!("{err}"),
            format!("{err:?}"),
            format!("{:#}", anyhow!(err)),
        ];
        // The leak is real: before redaction the client's error carries the key.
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
            // The client may reformat what it prints: a slash added, the
            // websocket scheme, pairs reordered, or no URL around the key.
            let reformatted = url.replace("https://", "wss://");
            for text in [
                format!("error sending request for url ({url}): refused"),
                format!("logs_subscribe {reformatted}: closed"),
                format!("stray {KEY} in a body"),
            ] {
                let redacted = redact_with(&text, &url);
                assert!(!redacted.contains(KEY), "{url}: {redacted}");
            }
            let redacted = redact_with(&format!("url ({url}) failed"), &url);
            assert_eq!(redacted, format!("url ({host_only}) failed"));
        }
        // A short password has no part long enough to strip by value, but its
        // URL is still cut to the host.
        let short = "https://u:pw12345@rpc.example.com";
        assert_eq!(
            redact_with(&format!("({short})"), short),
            "(https://rpc.example.com/…)"
        );
    }

    #[test]
    fn a_repeated_endpoint_is_accepted_and_a_different_one_fails_closed() {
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
            !message.contains(KEY) && !message.contains("SUPERSECRET9876"),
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

    #[test]
    fn ensure_not_mainnet_passes_when_the_endpoint_is_unreachable() {
        // Fail-open on a read error is deliberate — a booting validator is the
        // common case and must not be reported as mainnet.
        let client = chain::rpc("http://127.0.0.1:1");
        assert!(ensure_not_mainnet(&client).is_ok());
    }
}
