//! `cancel-quote`: zero every level of one vault's profile, signed and paid
//! by the quote key alone.
//!
//! The program has no cancel instruction, so the cancel is a
//! `set_liquidity_profile` with an all-zero profile. It is reversible — the
//! node quotes again unless it is stopped first — and needs neither the
//! leader nor the admin key. When the quote key is the one in doubt, or holds
//! no SOL, `freeze-vault` (the admin pays) is the stop instead.

use crate::chain::Chain;
use crate::config::Config;
use crate::market::MarketRead;
use crate::shell::{Operation, Plan, PlanError, PlannedTx};
use anyhow::anyhow;
use dropset_sdk::quoting::{set_liquidity_profile_ix, PROFILE_BYTES};
use solana_pubkey::Pubkey;

/// The help text the command prints.
pub const HELP: &str = "cancel-quote --vault <n>: zero every level of vault #n's profile, \
     signed and paid by the quote key. Reversible: the node will quote again unless it is \
     stopped first. The program has no pause: close-vault and freeze-vault are the stops that \
     hold, and both are PERMANENT.";

pub struct CancelQuote {
    /// The vault's per-market number.
    pub vault: u64,
}

impl Operation for CancelQuote {
    fn name(&self) -> &'static str {
        "cancel-quote"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("quote", config.quote)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let market = MarketRead::read(config, chain)?;
        let (idx, vault) = market.vault(self.vault)?;
        let refuse = |why: String| PlanError::Refused(anyhow!("vault #{}: {why}", self.vault));
        if vault.tombstoned != 0 {
            return Err(refuse(
                "closed — matching never visits it; nothing to cancel".into(),
            ));
        }
        let authority = Pubkey::new_from_array(vault.quote_authority);
        if authority != config.quote {
            return Err(refuse(format!(
                "its quote authority is {authority}, not the configured quote key {} — \
                 freeze-vault (the admin signs) stops it without the quote key",
                config.quote
            )));
        }
        let (bids, asks) = vault.profile.size_bps_sums();
        if (bids, asks) == (0, 0) {
            return Err(refuse(
                "every level is already zero — nothing to send".into(),
            ));
        }
        let mut state = idx.to_le_bytes().to_vec();
        state.extend(vault.seq.get().to_le_bytes());
        state.extend(vault.quote_authority);
        state.extend([vault.frozen, vault.tombstoned]);
        state.extend(bytemuck::bytes_of(&vault.profile));
        Ok(Plan {
            lines: vec![
                format!("market {}", market.address),
                format!(
                    "vault #{} (sector {idx}), leader {}{}",
                    self.vault,
                    Pubkey::new_from_array(vault.leader),
                    if vault.frozen != 0 { ", frozen" } else { "" }
                ),
                format!("quoting now: bids {bids} bps, asks {asks} bps"),
                "zeroes every level; the node will quote again unless it is stopped first"
                    .to_string(),
            ],
            permanent: false,
            txs: vec![PlannedTx {
                label: "set_liquidity_profile (all zero)".into(),
                signers: vec![("quote", config.quote)],
                instructions: vec![set_liquidity_profile_ix(
                    config.cluster.deployment(),
                    config.quote,
                    market.address,
                    idx,
                    [0u8; PROFILE_BYTES],
                )],
            }],
            state,
            log_fields: vec![("vault", self.vault.to_string())],
        })
    }
}
