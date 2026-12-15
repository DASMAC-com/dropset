//! The leader's two rotations: `rotate-leader` hands the vault to a new
//! leader key, and `rotate-quote` names a new quote authority.
//!
//! `rotate-leader` is copied from the existing cockpit's rotation without its
//! roster lookups. The program asks for both keys in one transaction, the old
//! leader paying and the new one co-signing, so both must be served by the SSH
//! agent before any plan is shown: [`RotateLeader::roles`] names both. Its
//! refusals are the program's own, checked against the plan's read: the vault
//! is not frozen, and the new key is neither the current leader nor the zero
//! address, leads no open vault on the market, and holds no depositor position
//! on this one. Only the leader moves; the quote authority, the shares and the
//! vault's number stay.
//!
//! `rotate-quote` is the leader's alone: the program never asks the old quote
//! key, so it is the rotation to use when that key is in doubt.

use crate::builders::{set_leader_ix, set_quote_authority_ix, vault_depositor_pda};
use crate::chain::Chain;
use crate::config::Config;
use crate::market::{vault_state, MarketRead};
use crate::shell::{Operation, Plan, PlanError, PlannedTx};
use anyhow::anyhow;
use solana_pubkey::Pubkey;

/// The help text `rotate-leader` prints.
pub const ROTATE_LEADER_HELP: &str = "rotate-leader --vault <n> --new-leader <pubkey>: hand \
     vault #n to a new leader key; the old and the new leader both sign, the old one paying, \
     so the SSH agent must serve both. PERMANENT: undoing it needs the new key. Next: set \
     `leader` in the config to the new key. A lost leader key cannot be rotated away: \
     cancel-quote and freeze-vault are the stops that still work.";

/// The help text `rotate-quote` prints.
pub const ROTATE_QUOTE_HELP: &str = "rotate-quote --vault <n> --new-quote <pubkey>: set vault \
     #n's quote authority, signed and paid by the leader key alone. Use it when the quote key \
     is in doubt: the old quote key is not needed. Reversible: the leader key can set it again. \
     Next: set `quote` in the config to the new key, which the SSH agent must serve.";

pub struct RotateLeader {
    pub vault: u64,
    pub new_leader: Pubkey,
}

impl Operation for RotateLeader {
    fn name(&self) -> &'static str {
        "rotate-leader"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("leader", config.leader), ("new leader", self.new_leader)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let refuse = |why: String| PlanError::Refused(anyhow!("vault #{}: {why}", self.vault));
        let new = self.new_leader;
        if new == Pubkey::default() {
            return Err(refuse("the zero address cannot lead a vault".into()));
        }
        if new == config.leader {
            return Err(refuse(format!(
                "{new} is the configured leader already — nothing to send"
            )));
        }
        if new == config.admin || new == config.quote {
            return Err(refuse(format!(
                "{new} is the configured admin or quote key — one address per role"
            )));
        }
        let market = MarketRead::read(config, chain)?;
        let (idx, vault) = market.led_vault(self.vault, &config.leader)?;
        if vault.frozen != 0 {
            return Err(refuse(
                "frozen — a frozen vault's leader cannot move".into(),
            ));
        }
        // One open vault per leader per market, the program's
        // `leads_open_vault`: a frozen vault counts whether or not it is
        // closed, an unfrozen closed one does not.
        let led_by_new: Vec<u64> = market
            .occupied()
            .into_iter()
            .filter(|(_, v)| v.leader == new.to_bytes() && (v.frozen != 0 || v.tombstoned == 0))
            .map(|(_, v)| v.seq.get())
            .collect();
        if let Some(other) = led_by_new.first() {
            return Err(refuse(format!(
                "{new} already leads vault #{other} on this market — one open vault per leader"
            )));
        }
        // Ownership, not lamports, is the program's test: anyone can send
        // lamports to the address, and a closed position reads as absent.
        let depositor = vault_depositor_pda(config.cluster, &market.address, idx, &new);
        let owned = chain
            .account(&depositor)
            .map_err(|e| PlanError::Read(e.context("read the new leader's depositor position")))?
            .is_some_and(|a| a.owner == config.cluster.program_id());
        if owned {
            return Err(refuse(format!(
                "{new} holds a depositor position on it — a leader never also deposits into \
                 its own vault; withdraw that position first"
            )));
        }
        let balance = chain
            .balance(&new)
            .map_err(|e| PlanError::Read(e.context("read the new leader's balance")))?;
        let mut lines = vec![
            format!("market {}", market.address),
            format!(
                "vault #{} (sector {idx}){}",
                self.vault,
                if vault.tombstoned != 0 {
                    ", closed"
                } else {
                    ""
                }
            ),
            format!("leader {} -> {new}", config.leader),
            "quoting unchanged: the quote authority, the shares and the vault number stay"
                .to_string(),
            "undoing it needs the new key; set `leader` in the config to it afterwards".to_string(),
        ];
        if balance == 0 {
            lines.push(format!(
                "warning: {new} holds no SOL, and pays for its own commands afterwards"
            ));
        }
        let mut state = vault_state(idx, &vault);
        state.push(u8::from(balance == 0));
        Ok(Plan {
            lines,
            permanent: true,
            txs: vec![PlannedTx {
                label: "set_leader".into(),
                signers: vec![("leader", config.leader), ("new leader", new)],
                instructions: vec![set_leader_ix(
                    config.cluster,
                    &config.leader,
                    &new,
                    &market.address,
                    idx,
                )],
            }],
            state,
            log_fields: vec![
                ("vault", self.vault.to_string()),
                ("new_leader", new.to_string()),
            ],
        })
    }
}

pub struct RotateQuote {
    pub vault: u64,
    pub new_quote: Pubkey,
}

impl Operation for RotateQuote {
    fn name(&self) -> &'static str {
        "rotate-quote"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("leader", config.leader)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let refuse = |why: String| PlanError::Refused(anyhow!("vault #{}: {why}", self.vault));
        let new = self.new_quote;
        if new == Pubkey::default() {
            return Err(refuse(
                "the zero address cannot be a quote authority".into(),
            ));
        }
        // The plan says to set `quote` in the config to the new key, and the
        // config refuses two roles sharing an address.
        if new == config.leader || new == config.admin {
            return Err(refuse(format!(
                "{new} is the configured leader or admin key — one address per role"
            )));
        }
        let market = MarketRead::read(config, chain)?;
        let (idx, vault) = market.led_vault(self.vault, &config.leader)?;
        let old = Pubkey::new_from_array(vault.quote_authority);
        if old == new {
            return Err(refuse(format!(
                "its quote authority is already {new} — nothing to send"
            )));
        }
        let mut state = vault_state(idx, &vault);
        state.extend(vault.quote_authority);
        Ok(Plan {
            lines: vec![
                format!("market {}", market.address),
                format!(
                    "vault #{} (sector {idx}), leader {}",
                    self.vault, config.leader
                ),
                format!("quote authority {old} -> {new}"),
                "the old quote key is not needed and can no longer quote; set `quote` in the \
                 config, and the node's quote key, to the new one"
                    .to_string(),
            ],
            permanent: false,
            txs: vec![PlannedTx {
                label: "set_quote_authority".into(),
                signers: vec![("leader", config.leader)],
                instructions: vec![set_quote_authority_ix(
                    config.cluster,
                    &config.leader,
                    &market.address,
                    idx,
                    &new,
                )],
            }],
            state,
            log_fields: vec![
                ("vault", self.vault.to_string()),
                ("new_quote", new.to_string()),
            ],
        })
    }
}
