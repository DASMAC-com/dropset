//! The one market read a plan rests on: the config's market account, every
//! vault in it, found by its per-market number.

use crate::chain::Chain;
use crate::config::Config;
use crate::shell::PlanError;
use anyhow::anyhow;
use dropset_sdk::layout::{MarketView, Vault};
use solana_pubkey::Pubkey;

/// The config's market as one read found it.
pub struct MarketRead {
    pub address: Pubkey,
    data: Vec<u8>,
}

impl MarketRead {
    /// Read the config's market: refused when it is absent, owned by another
    /// program, or does not decode.
    pub fn read(config: &Config, chain: &dyn Chain) -> Result<Self, PlanError> {
        let address = config.market();
        let account = chain
            .account(&address)
            .map_err(|e| PlanError::Read(e.context("read the market")))?
            .ok_or_else(|| {
                PlanError::Refused(anyhow!(
                    "no market at {address} for base {} and quote {} on {}",
                    config.base_mint,
                    config.quote_mint,
                    config.cluster.label()
                ))
            })?;
        if account.owner != config.cluster.program_id() {
            return Err(PlanError::Refused(anyhow!(
                "{address} is owned by {}, not the Dropset program",
                account.owner
            )));
        }
        MarketView::load(&account.data)
            .map_err(|_| PlanError::Refused(anyhow!("{address} does not decode as a market")))?;
        Ok(Self {
            address,
            data: account.data,
        })
    }

    fn view(&self) -> MarketView<'_> {
        MarketView::load(&self.data).expect("decoded when read")
    }

    /// Vault `#seq` and its sector index, among the sectors in use. Refused
    /// when no vault carries that number.
    pub fn vault(&self, seq: u64) -> Result<(u32, Vault), PlanError> {
        self.view()
            .sectors()
            .iter()
            .enumerate()
            .find(|(_, v)| !v.is_free() && v.seq.get() == seq)
            .map(|(idx, v)| (idx as u32, *v))
            .ok_or_else(|| {
                PlanError::Refused(anyhow!("no vault #{seq} on the market {}", self.address))
            })
    }
}
