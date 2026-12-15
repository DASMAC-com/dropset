//! `create-vault`: create a vault on the config's market for a leader, on
//! the admin path: the admin key signs and pays, passes the leader as an
//! override, and its create fee is waived. Outside deposits start closed
//! (`open-vault` opens them).

use crate::builders::{create_vault_ix, transfer_ix, NewVault, RENT_TOPUP_LAMPORTS};
use crate::chain::Chain;
use crate::config::Config;
use crate::market::MarketRead;
use crate::registry::RegistryRead;
use crate::shell::{Operation, Plan, PlanError, PlannedTx};
use crate::vault_admin::{percent, PPM};
use anyhow::anyhow;
use solana_pubkey::Pubkey;

/// The help text the command prints.
pub const HELP: &str = "create-vault --name <name> --leader <pubkey> --quote <pubkey> \
     --perf-fee-ppm <ppm>: create a vault on the config's market for the leader, quoted by the \
     quote key, with a performance fee in parts per million; signed and paid by the admin key, \
     its fee waived. Ended by close-vault or freeze-vault, both PERMANENT. Outside deposits start \
     closed: open-vault opens them.";

/// A vault name's longest length, in bytes.
pub const VAULT_NAME_LEN: usize = 32;

pub struct CreateVault {
    pub name: String,
    pub leader: Pubkey,
    pub quote_authority: Pubkey,
    pub perf_fee_ppm: u32,
}

impl CreateVault {
    /// The program's name rule (printable ASCII, at most
    /// [`VAULT_NAME_LEN`] bytes, stored zero-padded), plus the tool's own:
    /// not empty, since an unset name is the program's empty string.
    fn packed_name(&self) -> Option<[u8; VAULT_NAME_LEN]> {
        let bytes = self.name.as_bytes();
        if bytes.is_empty()
            || bytes.len() > VAULT_NAME_LEN
            || !bytes.iter().all(|b| (0x20..=0x7E).contains(b))
        {
            return None;
        }
        let mut out = [0u8; VAULT_NAME_LEN];
        out[..bytes.len()].copy_from_slice(bytes);
        Some(out)
    }
}

impl Operation for CreateVault {
    fn name(&self) -> &'static str {
        "create-vault"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("admin", config.admin)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let refuse = |why: String| PlanError::Refused(anyhow!("{why}"));
        let name = self.packed_name().ok_or_else(|| {
            refuse(format!(
                "the name must be 1 to {VAULT_NAME_LEN} printable ASCII characters"
            ))
        })?;
        if self.perf_fee_ppm > PPM {
            return Err(refuse(format!(
                "a performance fee of {} ppm is over 100% ({PPM} ppm)",
                self.perf_fee_ppm
            )));
        }
        if self.quote_authority == Pubkey::default() || self.leader == Pubkey::default() {
            return Err(refuse(
                "the leader and quote keys must not be all zero".into(),
            ));
        }
        if self.leader == config.admin {
            return Err(refuse(format!(
                "the leader {} is the admin key — each role is its own key",
                self.leader
            )));
        }
        let registry = RegistryRead::read_as_admin(config, chain)?;
        let market = MarketRead::read(config, chain)?;
        let header = market.header();
        let vaults = market.occupied();
        // One open vault per leader per market: a frozen vault counts, an
        // unfrozen closed one does not (the program's `leads_open_vault`).
        if let Some((_, v)) = vaults.iter().find(|(_, v)| {
            v.leader == self.leader.to_bytes() && (v.frozen != 0 || v.tombstoned == 0)
        }) {
            return Err(refuse(format!(
                "{} already leads vault #{} on this market",
                self.leader,
                v.seq.get()
            )));
        }
        if let Some((_, v)) = vaults
            .iter()
            .find(|(_, v)| v.name.eq_ignore_ascii_case(&name))
        {
            return Err(refuse(format!(
                "the name `{}` is taken by vault #{}",
                self.name,
                v.seq.get()
            )));
        }
        let active = header.active_count.get();
        let cap = u32::from(registry.header.max_vaults_per_market);
        if active >= cap {
            return Err(refuse(format!(
                "the market holds {active} vaults, the registry's cap of {cap}"
            )));
        }
        let seq = header.next_vault_seq.get() + 1;
        let fee_mint = Pubkey::new_from_array(header.fee_config.mint);
        let fee_program = Pubkey::new_from_array(header.fee_config.token_program);
        let mut state = registry.admin_bytes();
        state.extend(header.next_vault_seq.get().to_le_bytes());
        state.extend(active.to_le_bytes());
        Ok(Plan {
            lines: vec![
                format!("market {}", market.address),
                format!("vault #{seq} `{}`, to be created", self.name),
                format!("leader {}", self.leader),
                format!("quote authority {}", self.quote_authority),
                format!(
                    "performance fee {} ppm ({})",
                    self.perf_fee_ppm,
                    percent(self.perf_fee_ppm)
                ),
                "outside deposits start closed; the create fee is waived".to_string(),
                format!(
                    "the admin key also tops the market up by {RENT_TOPUP_LAMPORTS} lamports of \
                     rent, reclaimed when it closes"
                ),
            ],
            permanent: false,
            txs: vec![PlannedTx {
                label: "create_vault".into(),
                signers: vec![("admin", config.admin)],
                instructions: vec![
                    create_vault_ix(
                        config.cluster,
                        &config.admin,
                        &market.address,
                        &fee_mint,
                        &fee_program,
                        &NewVault {
                            leader: self.leader,
                            quote_authority: self.quote_authority,
                            perf_fee_rate: self.perf_fee_ppm,
                            name: &self.name,
                        },
                    ),
                    transfer_ix(&config.admin, &market.address, RENT_TOPUP_LAMPORTS),
                ],
            }],
            state,
            log_fields: vec![
                ("vault", seq.to_string()),
                ("leader", self.leader.to_string()),
            ],
        })
    }
}
