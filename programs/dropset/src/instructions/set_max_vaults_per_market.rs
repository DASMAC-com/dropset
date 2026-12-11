//! Per-market vault cap lever.
//!
//! `max_vaults_per_market` lives in the registry header and was written
//! only at `init`. `set_max_vaults_per_market` retunes it in place: a
//! single-byte write with no account layout change. Unlike the
//! `set_registry_defaults` fields, this one is not stamped onto markets at
//! creation — `create_vault` reads it live — so the write takes effect on
//! every market at once.
//!
//! The value is bounded to `1..=MAX_VAULTS_PER_MARKET_BOUND`. Zero would
//! refuse every `create_vault` on every market; above the bound, a take on
//! the default heap faults (see `MAX_VAULTS_PER_MARKET_BOUND`).
//!
//! Lowering the cap below a market's current `active_count` is allowed:
//! existing vaults stay open, and that market's `create_vault` refuses with
//! `VaultCapExceeded` until closes bring the count below the cap — the
//! check `create_vault` already makes. See the architecture spec,
//! § SetMaxVaultsPerMarket.

use anchor_lang::prelude::*;

use crate::{
    errors::DropsetError, events::SetMaxVaultsPerMarketEvent, Registry, MAX_VAULTS_PER_MARKET_BOUND,
};

#[event_cpi]
#[derive(Accounts)]
pub struct SetMaxVaultsPerMarket {
    /// Registry admin — the only signer this lever accepts.
    pub admin: Signer,
    /// Singleton registry. `mut` for the cap write; also read for the
    /// admin-membership check.
    #[account(mut, seeds = [b"registry"], bump = registry.bump)]
    pub registry: Registry,
}

impl SetMaxVaultsPerMarket {
    /// Write the new cap and return the [`SetMaxVaultsPerMarketEvent`]
    /// payload for `lib.rs` to dispatch through `emit_cpi!`.
    #[inline(always)]
    pub fn set_max_vaults_per_market(
        &mut self,
        max_vaults_per_market: u8,
    ) -> Result<SetMaxVaultsPerMarketEvent> {
        // Admin-only — gated at the dispatcher via `#[access_control]`
        // (`lib.rs`), so the caller is already a known admin here.
        require!(
            (1..=MAX_VAULTS_PER_MARKET_BOUND).contains(&max_vaults_per_market),
            DropsetError::InvalidMaxVaultsPerMarket
        );
        let old_max_vaults_per_market = self.registry.max_vaults_per_market;
        self.registry.max_vaults_per_market = max_vaults_per_market;
        Ok(SetMaxVaultsPerMarketEvent {
            old_max_vaults_per_market,
            max_vaults_per_market,
        })
    }
}
