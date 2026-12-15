//! `add-admin` and `remove-admin`: the registry's admin set, changed by the
//! admin key, which signs and pays (and takes the refund on a removal).

use crate::builders::{add_admin_ix, remove_admin_ix};
use crate::chain::Chain;
use crate::config::Config;
use crate::registry::RegistryRead;
use crate::shell::{Operation, Plan, PlanError, PlannedTx};
use anyhow::anyhow;
use solana_pubkey::Pubkey;

/// The help text `add-admin` prints.
pub const ADD_ADMIN_HELP: &str = "add-admin --address <pubkey>: add an address to the \
     registry's admin set, signed and paid by the admin key. Reversible: remove-admin takes it \
     out.";

/// The help text `remove-admin` prints.
pub const REMOVE_ADMIN_HELP: &str = "remove-admin --address <pubkey>: remove an address from \
     the registry's admin set, signed and paid by the admin key, which takes the rent refund. Refuses \
     the configured admin key itself and the last admin. Reversible: add-admin puts it back.";

pub struct AddAdmin {
    pub address: Pubkey,
}

impl Operation for AddAdmin {
    fn name(&self) -> &'static str {
        "add-admin"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("admin", config.admin)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        if self.address == Pubkey::default() {
            return Err(PlanError::Refused(anyhow!(
                "the all-zero address is not an admin"
            )));
        }
        let registry = RegistryRead::read_as_admin(config, chain)?;
        if registry.admins.contains(&self.address) {
            return Err(PlanError::Refused(anyhow!(
                "{} is already an admin — nothing to send",
                self.address
            )));
        }
        Ok(admin_plan(
            config,
            &registry,
            format!("adds {}", self.address),
            "add_admin",
            add_admin_ix(config.cluster, &config.admin, &self.address),
            self.address,
        ))
    }
}

pub struct RemoveAdmin {
    pub address: Pubkey,
}

impl Operation for RemoveAdmin {
    fn name(&self) -> &'static str {
        "remove-admin"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("admin", config.admin)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let refuse = |why: String| PlanError::Refused(anyhow!("{why}"));
        if self.address == config.admin {
            return Err(refuse(format!(
                "{} is the configured admin key, the one signing — remove it from another \
                 admin's config",
                self.address
            )));
        }
        let registry = RegistryRead::read(config, chain)?;
        if registry.admins == [self.address] {
            return Err(refuse(format!(
                "{} is the last admin — the registry keeps at least one",
                self.address
            )));
        }
        registry.require_admin(config)?;
        if !registry.admins.contains(&self.address) {
            return Err(refuse(format!(
                "{} is not an admin — nothing to send",
                self.address
            )));
        }
        Ok(admin_plan(
            config,
            &registry,
            format!(
                "removes {}; the freed rent goes to the admin key",
                self.address
            ),
            "remove_admin",
            remove_admin_ix(config.cluster, &config.admin, &self.address),
            self.address,
        ))
    }
}

fn admin_plan(
    config: &Config,
    registry: &RegistryRead,
    change: String,
    label: &str,
    instruction: solana_instruction::Instruction,
    address: Pubkey,
) -> Plan {
    let mut lines = vec![format!(
        "registry {}: {} admin(s)",
        registry.address,
        registry.admins.len()
    )];
    lines.extend(registry.admins.iter().map(|a| format!("  admin {a}")));
    lines.push(change);
    Plan {
        lines,
        permanent: false,
        txs: vec![PlannedTx {
            label: label.into(),
            signers: vec![("admin", config.admin)],
            instructions: vec![instruction],
        }],
        state: registry.admin_bytes(),
        log_fields: vec![("address", address.to_string())],
    }
}
