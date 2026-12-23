//! `set-vault-cap`: the registry's cap on active vaults per market, set by
//! the admin key, which signs and pays. The cap is registry-wide and read
//! live by every `create_vault`, so the plan shows it beside the config's
//! market's active vault count.

use crate::builders::set_max_vaults_per_market_ix;
use crate::chain::Chain;
use crate::config::Config;
use crate::market::MarketRead;
use crate::registry::RegistryRead;
use crate::shell::{Operation, Plan, PlanError, PlannedTx};
use anyhow::anyhow;
use solana_pubkey::Pubkey;

/// The highest cap the program accepts: its `MAX_VAULTS_PER_MARKET_BOUND`,
/// copied here because the tool does not depend on the program crate. A
/// higher one is rejected with `InvalidMaxVaultsPerMarket`. [`HELP`] and
/// docs/interface/admin-tool.md spell the range out, so a change here
/// changes both.
pub const MAX_VAULT_CAP: u8 = 10;

/// The help text the command prints.
pub const HELP: &str = "set-vault-cap --cap <count>: set the registry's cap on active vaults \
     per market, 1 to 10, signed and paid by the admin key. It applies to every market at once; \
     a cap at or under a market's active count closes nothing, but refuses its creates until \
     closes bring the count under it. Refuses an unchanged cap, and needs the config's market. \
     Reversible: set it again.";

pub struct SetVaultCap {
    pub cap: u8,
}

impl Operation for SetVaultCap {
    fn name(&self) -> &'static str {
        "set-vault-cap"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("admin", config.admin)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let refuse = |why: String| PlanError::Refused(anyhow!("{why}"));
        if !(1..=MAX_VAULT_CAP).contains(&self.cap) {
            return Err(refuse(format!(
                "a cap of {} is outside the program's 1 to {MAX_VAULT_CAP}",
                self.cap
            )));
        }
        let registry = RegistryRead::read_as_admin(config, chain)?;
        let current = registry.header.max_vaults_per_market;
        if current == self.cap {
            return Err(refuse(format!(
                "the cap is already {current} — nothing to send"
            )));
        }
        let market = MarketRead::read(config, chain)?;
        let active = market.header().active_count.get();
        let mut lines = vec![
            format!("registry {}: vault cap {current}", registry.address),
            format!("market {}: {active} active vault(s)", market.address),
            format!("sets the cap to {}, on every market", self.cap),
        ];
        if active >= u32::from(self.cap) {
            lines.push(format!(
                "this market's {active} vaults stay open, but its creates refuse until closes \
                 bring the count under {}",
                self.cap
            ));
        }
        let mut state = registry.admin_bytes();
        state.push(current);
        state.extend(active.to_le_bytes());
        Ok(Plan {
            lines,
            permanent: false,
            txs: vec![PlannedTx {
                label: "set_max_vaults_per_market".into(),
                signers: vec![("admin", config.admin)],
                instructions: vec![set_max_vaults_per_market_ix(
                    config.cluster,
                    &config.admin,
                    self.cap,
                )],
            }],
            state,
            log_fields: vec![
                ("old_cap", current.to_string()),
                ("cap", self.cap.to_string()),
            ],
        })
    }
}
