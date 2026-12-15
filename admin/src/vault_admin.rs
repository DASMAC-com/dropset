//! The admin key's vault setters: `set-leader-share` and `freeze-vault`.
//!
//! Each is one transaction the admin key signs and pays, and each pins the
//! vault's number read at plan time as the instruction's `expected_seq`, so
//! the program refuses a sector closed and reused between the read and the
//! send; the shell's re-read refuses one reused before the `yes`.

use crate::builders::{freeze_vault_ix, set_min_leader_share_ix};
use crate::chain::Chain;
use crate::config::Config;
use crate::market::{vault_state, MarketRead};
use crate::registry::RegistryRead;
use crate::shell::{Operation, Plan, PlanError, PlannedTx};
use anyhow::anyhow;
use solana_pubkey::Pubkey;

/// 100%, in parts per million.
pub const PPM: u32 = 1_000_000;

/// The help text `set-leader-share` prints.
pub const SET_LEADER_SHARE_HELP: &str = "set-leader-share --vault <n> --share-ppm <ppm>: set \
     vault #n's minimum leader share, in parts per million of total shares (1000000 is a \
     leader-only vault), signed and paid by the admin key. Reversible: run it again with \
     another share.";

/// The help text `freeze-vault` prints.
pub const FREEZE_VAULT_HELP: &str = "freeze-vault --vault <n>: freeze vault #n, signed and paid \
     by the admin key. PERMANENT: there is no unfreeze. The one stop that needs neither the \
     leader nor the quote key. Matching skips it; leader-withdraw --percent 100, signed by the \
     leader key, then drains the leader's stake, the minimum leader share waived.";

pub struct SetLeaderShare {
    pub vault: u64,
    /// The new floor, in parts per million of total shares.
    pub share_ppm: u32,
}

impl Operation for SetLeaderShare {
    fn name(&self) -> &'static str {
        "set-leader-share"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("admin", config.admin)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let refuse = |why: String| PlanError::Refused(anyhow!("vault #{}: {why}", self.vault));
        if self.share_ppm > PPM {
            return Err(refuse(format!(
                "a share of {} ppm is over 100% ({PPM} ppm)",
                self.share_ppm
            )));
        }
        let registry = RegistryRead::read_as_admin(config, chain)?;
        let market = MarketRead::read(config, chain)?;
        let (idx, vault) = market.live_vault(self.vault)?;
        let now = vault.min_leader_share.get();
        if now == self.share_ppm {
            return Err(refuse(format!(
                "its minimum leader share is already {now} ppm — nothing to send"
            )));
        }
        let mut state = vault_state(idx, &vault);
        state.extend(registry.admin_bytes());
        Ok(Plan {
            lines: vec![
                format!("market {}", market.address),
                format!(
                    "vault #{} (sector {idx}), leader {}",
                    self.vault,
                    Pubkey::new_from_array(vault.leader)
                ),
                format!(
                    "minimum leader share: {now} ppm -> {} ppm ({})",
                    self.share_ppm,
                    percent(self.share_ppm)
                ),
            ],
            permanent: false,
            txs: vec![PlannedTx {
                label: "set_min_leader_share".into(),
                signers: vec![("admin", config.admin)],
                instructions: vec![set_min_leader_share_ix(
                    config.cluster,
                    &config.admin,
                    &market.address,
                    idx,
                    vault.seq.get(),
                    self.share_ppm,
                )],
            }],
            state,
            log_fields: vec![
                ("vault", self.vault.to_string()),
                ("share_ppm", self.share_ppm.to_string()),
            ],
        })
    }
}

pub struct FreezeVault {
    pub vault: u64,
}

impl Operation for FreezeVault {
    fn name(&self) -> &'static str {
        "freeze-vault"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("admin", config.admin)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let registry = RegistryRead::read_as_admin(config, chain)?;
        let market = MarketRead::read(config, chain)?;
        let (idx, vault) = market.vault(self.vault)?;
        if vault.frozen != 0 {
            return Err(PlanError::Refused(anyhow!(
                "vault #{} is already frozen — nothing to send",
                self.vault
            )));
        }
        let mut state = vault_state(idx, &vault);
        state.extend(registry.admin_bytes());
        let leader = Pubkey::new_from_array(vault.leader);
        // A closed vault no longer bars its leader; freezing it puts the
        // bar back, which is the freeze's only effect there.
        let effect = if vault.tombstoned != 0 {
            "already closed: the freeze's only effect is to bar its leader again".to_string()
        } else {
            "stops matching against it, and blanks and locks its name".to_string()
        };
        Ok(Plan {
            lines: vec![
                format!("market {}", market.address),
                format!("vault #{} (sector {idx}), leader {leader}", self.vault),
                effect,
                format!(
                    "bars {leader} from leading a vault on this market until the sector is \
                     reclaimed; there is no unfreeze"
                ),
            ],
            permanent: true,
            txs: vec![PlannedTx {
                label: "freeze_vault".into(),
                signers: vec![("admin", config.admin)],
                instructions: vec![freeze_vault_ix(
                    config.cluster,
                    &config.admin,
                    &market.address,
                    idx,
                    vault.seq.get(),
                )],
            }],
            state,
            log_fields: vec![("vault", self.vault.to_string())],
        })
    }
}

/// `ppm` as a percentage, to two places.
pub fn percent(ppm: u32) -> String {
    format!("{}.{:02}%", ppm / 10_000, (ppm % 10_000) / 100)
}
