//! `create-market`: create the market for a `(base, quote)` mint pair,
//! signed and paid by the admin key, its create fee waived.

use crate::builders::{
    create_market_ix, is_token_program, market_pda, transfer_ix, RENT_TOPUP_LAMPORTS,
};
use crate::chain::Chain;
use crate::config::Config;
use crate::registry::RegistryRead;
use crate::shell::{Operation, Plan, PlanError, PlannedTx};
use anyhow::anyhow;
use dropset_util::localnet::SYSTEM_PROGRAM_ID;
use solana_pubkey::Pubkey;

/// The help text the command prints.
pub const HELP: &str = "create-market --base-mint <pubkey> --quote-mint <pubkey>: create the \
     market for the two mints, signed and paid by the admin key, its fee waived. PERMANENT: no \
     command removes a market. Next: create-vault.";

/// An SPL `Mint` account's size; Token-2022 mints with extensions are longer.
const MINT_LEN: usize = 82;
/// The `is_initialized` byte's offset in a `Mint`.
const MINT_INITIALIZED_AT: usize = 45;

pub struct CreateMarket {
    pub base_mint: Pubkey,
    pub quote_mint: Pubkey,
}

/// The token program that owns `mint`, refused unless it is an initialized
/// mint of a token program a market leg may use.
fn token_program(chain: &dyn Chain, leg: &str, mint: &Pubkey) -> Result<Pubkey, PlanError> {
    let account = chain
        .account(mint)
        .map_err(|e| PlanError::Read(e.context(format!("read the {leg} mint"))))?
        .ok_or_else(|| PlanError::Refused(anyhow!("the {leg} mint {mint} does not exist")))?;
    let initialized = account.data.len() >= MINT_LEN && account.data[MINT_INITIALIZED_AT] == 1;
    if !is_token_program(&account.owner) || !initialized {
        return Err(PlanError::Refused(anyhow!(
            "the {leg} mint {mint} is not an initialized token mint (owner {})",
            account.owner
        )));
    }
    Ok(account.owner)
}

impl Operation for CreateMarket {
    fn name(&self) -> &'static str {
        "create-market"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("admin", config.admin)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        if self.base_mint == self.quote_mint {
            return Err(PlanError::Refused(anyhow!(
                "the base and quote mints are the same mint"
            )));
        }
        let registry = RegistryRead::read_as_admin(config, chain)?;
        let market = market_pda(config.cluster, &self.base_mint, &self.quote_mint);
        let existing = chain
            .account(&market)
            .map_err(|e| PlanError::Read(e.context("read the market")))?;
        // Lamports sent to the address ahead of the create leave a
        // System-owned account with no data, which the program's `init`
        // takes over; anything else there is a market, or an account the
        // create would fail on.
        match existing {
            Some(a) if a.owner == config.cluster.program_id() => {
                return Err(PlanError::Refused(anyhow!(
                    "the market {market} for these mints already exists — nothing to send"
                )));
            }
            Some(a) if a.owner != SYSTEM_PROGRAM_ID || !a.data.is_empty() => {
                return Err(PlanError::Refused(anyhow!(
                    "{market}, these mints' market address, holds an account owned by {} — the \
                     create would fail",
                    a.owner
                )));
            }
            _ => {}
        }
        let base_program = token_program(chain, "base", &self.base_mint)?;
        let quote_program = token_program(chain, "quote", &self.quote_mint)?;
        let fee = &registry.header.default_fee_config;
        let mut lines = vec![
            format!("market {market}, to be created"),
            format!(
                "base mint {} (token program {base_program})",
                self.base_mint
            ),
            format!(
                "quote mint {} (token program {quote_program})",
                self.quote_mint
            ),
            format!(
                "the admin key also tops the market up by {RENT_TOPUP_LAMPORTS} lamports of \
                 rent, reclaimed when it closes"
            ),
        ];
        if market != config.market() {
            lines.push(
                "the config names another market: set base_mint and quote_mint to these mints \
                 to run vault commands on this one"
                    .to_string(),
            );
        }
        let mut state = registry.admin_bytes();
        state.extend(base_program.to_bytes());
        state.extend(quote_program.to_bytes());
        Ok(Plan {
            lines,
            permanent: false,
            txs: vec![PlannedTx {
                label: "create_market".into(),
                signers: vec![("admin", config.admin)],
                instructions: vec![
                    create_market_ix(
                        config.cluster,
                        &config.admin,
                        &self.base_mint,
                        &base_program,
                        &self.quote_mint,
                        &quote_program,
                        &fee.mint,
                        &fee.token_program,
                    ),
                    transfer_ix(&config.admin, &market, RENT_TOPUP_LAMPORTS),
                ],
            }],
            state,
            log_fields: vec![("market", market.to_string())],
        })
    }
}
