//! `open-vault`: open one vault to outside depositors through the program's
//! two-key gate, after the existing cockpit's `outside` module.
//!
//! Both halves start unset at an admin `create-vault`. The leader's half
//! (`set_allow_outside_depositors`) is one transaction the leader key signs
//! and pays; the admin's (`set_outside_deposits_approved`, pinned to the
//! vault's number) is a second, the admin key's. Each half already set is
//! left out of the plan, so a run that stopped after the leader's half sends
//! only the admin's when run again, and a fully open vault is refused.

use crate::builders::{set_allow_outside_depositors_ix, set_outside_deposits_approved_ix};
use crate::chain::Chain;
use crate::config::Config;
use crate::market::{vault_state, MarketRead};
use crate::registry::RegistryRead;
use crate::shell::{Operation, Plan, PlanError, PlannedTx};
use anyhow::anyhow;
use solana_pubkey::Pubkey;

/// The help text the command prints.
pub const HELP: &str = "open-vault --vault <n>: open vault #n to outside depositors in two \
     transactions, the leader's allow, signed and paid by the leader key, then the admin's approval, signed and \
     paid by the admin key. Run again after a failure, it sends only the missing half. \
     PERMANENT: no command closes them again.";

pub struct OpenVault {
    pub vault: u64,
}

impl Operation for OpenVault {
    fn name(&self) -> &'static str {
        "open-vault"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("leader", config.leader), ("admin", config.admin)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let refuse = |why: String| PlanError::Refused(anyhow!("vault #{}: {why}", self.vault));
        let registry = RegistryRead::read_as_admin(config, chain)?;
        let market = MarketRead::read(config, chain)?;
        let (idx, vault) = market.vault(self.vault)?;
        if vault.frozen != 0 || vault.tombstoned != 0 {
            return Err(refuse("frozen or closed — it takes no deposits".into()));
        }
        let leader = Pubkey::new_from_array(vault.leader);
        let leader_half = vault.allow_outside_depositors == 0;
        let admin_half = vault.outside_deposits_approved == 0;
        if !leader_half && !admin_half {
            return Err(refuse(
                "already open to outside depositors — nothing to send".into(),
            ));
        }
        if leader_half && leader != config.leader {
            return Err(refuse(format!(
                "its leader is {leader}, not the configured leader key {}",
                config.leader
            )));
        }
        let mut txs = Vec::new();
        if leader_half {
            txs.push(PlannedTx {
                label: "set_allow_outside_depositors (leader half)".into(),
                signers: vec![("leader", config.leader)],
                instructions: vec![set_allow_outside_depositors_ix(
                    config.cluster,
                    &config.leader,
                    &market.address,
                    idx,
                    true,
                )],
            });
        }
        if admin_half {
            txs.push(PlannedTx {
                label: "set_outside_deposits_approved (admin half)".into(),
                signers: vec![("admin", config.admin)],
                instructions: vec![set_outside_deposits_approved_ix(
                    config.cluster,
                    &config.admin,
                    &market.address,
                    idx,
                    vault.seq.get(),
                    true,
                )],
            });
        }
        let half = |unset: bool| {
            if unset {
                "to send"
            } else {
                "already set — skipped"
            }
        };
        let mut state = vault_state(idx, &vault);
        state.extend(registry.admin_bytes());
        Ok(Plan {
            lines: vec![
                format!("market {}", market.address),
                format!("vault #{} (sector {idx}), leader {leader}", self.vault),
                format!("leader half: {}", half(leader_half)),
                format!("admin half:  {}", half(admin_half)),
            ],
            permanent: false,
            txs,
            state,
            log_fields: vec![("vault", self.vault.to_string())],
        })
    }
}
