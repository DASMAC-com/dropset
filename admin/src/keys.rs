//! The roles' addresses to SSH agent keys.
//!
//! The config names each role by its Solana address, never a secret. Each
//! address becomes an [`AgentSigner`] before any plan is shown — the SSH agent
//! serving that key signs every transaction, prompting the operator per
//! signature — so the tool never holds a role's private key. [`agent_key`]
//! refuses an address no agent serves, naming it.

use crate::agent_signer::AgentSigner;
use anyhow::{Context, Result};
use solana_pubkey::Pubkey;
use std::path::Path;
use std::str::FromStr;

/// Parse `arg` as the Solana address of `role`.
///
/// The value is never echoed: a pasted private key is the one wrong input
/// whose text must not reach the terminal, and "not an address" is enough to
/// act on.
pub fn parse_address(arg: &str, role: &str) -> Result<Pubkey> {
    Pubkey::from_str(arg).map_err(|_| {
        anyhow::anyhow!(
            "{role} must be a Solana address — the SSH agent holds the key (value not shown)"
        )
    })
}

/// The [`AgentSigner`] for `role` at `address`: the agent at `socket` when
/// given, otherwise the first discovered agent that serves it. Refused, naming
/// the address, when no agent does — the agent config does not list it, or
/// 1Password is locked.
pub fn agent_key(address: Pubkey, role: &str, socket: Option<&Path>) -> Result<AgentSigner> {
    AgentSigner::connect(address, socket).with_context(|| {
        format!(
            "{role} {address} is not served by an SSH agent — list it in the agent's config \
             and unlock 1Password, then run the command again"
        )
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_address_that_does_not_parse_is_refused_without_its_value() {
        // A 64-byte base58 secret is not a 32-byte address.
        let secret = bs58::encode([7u8; 64]).into_string();
        let err = parse_address(&secret, "leader").unwrap_err().to_string();
        assert!(err.contains("leader") && !err.contains(&secret), "{err}");
        let a = Pubkey::new_unique().to_string();
        assert_eq!(parse_address(&a, "leader").unwrap().to_string(), a);
    }

    #[test]
    fn an_address_no_agent_serves_is_refused_by_name() {
        let dead = std::env::temp_dir().join(format!("no-agent-{}.sock", std::process::id()));
        let a = Pubkey::new_unique();
        let err = agent_key(a, "quote", Some(&dead)).unwrap_err();
        let text = format!("{err:#}");
        assert!(
            text.contains("quote") && text.contains(&a.to_string()) && text.contains("not served"),
            "{text}"
        );
    }
}
