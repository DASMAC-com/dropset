//! The one market read a plan rests on: the config's market account, every
//! vault in it, found by its per-market number.

use crate::builders::{is_token_program, Legs};
use crate::chain::Chain;
use crate::config::Config;
use crate::shell::PlanError;
use anyhow::anyhow;
use dropset_sdk::layout::{MarketHeader, MarketView, Vault};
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

    /// The market's header.
    pub fn header(&self) -> MarketHeader {
        *self.view().header
    }

    /// Every sector in use, with its index: active, frozen and tombstoned.
    pub fn occupied(&self) -> Vec<(u32, Vault)> {
        self.view()
            .sectors()
            .iter()
            .enumerate()
            .filter(|(_, v)| !v.is_free())
            .map(|(idx, v)| (idx as u32, *v))
            .collect()
    }

    /// Vault `#seq` and its sector index, among the sectors in use. Refused
    /// when no vault carries that number.
    pub fn vault(&self, seq: u64) -> Result<(u32, Vault), PlanError> {
        self.occupied()
            .into_iter()
            .find(|(_, v)| v.seq.get() == seq)
            .ok_or_else(|| {
                PlanError::Refused(anyhow!("no vault #{seq} on the market {}", self.address))
            })
    }

    /// Vault `#seq` for `set-leader-share`: refused when it is frozen or
    /// closed, since neither takes a deposit and the leader's withdrawal
    /// skips the floor of either, so nothing reads the setting again.
    pub fn live_vault(&self, seq: u64) -> Result<(u32, Vault), PlanError> {
        let (idx, vault) = self.vault(seq)?;
        if vault.frozen != 0 || vault.tombstoned != 0 {
            return Err(PlanError::Refused(anyhow!(
                "vault #{seq} is frozen or closed — its leader-share floor no longer applies"
            )));
        }
        Ok((idx, vault))
    }

    /// Vault `#seq` for a leader-signed command: refused unless the
    /// configured leader key leads it, since the program checks that signer.
    pub fn led_vault(&self, seq: u64, leader: &Pubkey) -> Result<(u32, Vault), PlanError> {
        let (idx, vault) = self.vault(seq)?;
        let led_by = Pubkey::new_from_array(vault.leader);
        if led_by != *leader {
            return Err(PlanError::Refused(anyhow!(
                "vault #{seq} is led by {led_by}, not the configured leader key {leader}"
            )));
        }
        Ok((idx, vault))
    }

    /// The market's two legs: each mint's token program, read from the mint's
    /// owner (either may be Token-2022), and the treasuries the header names.
    pub fn legs(&self, chain: &dyn Chain) -> Result<Legs, PlanError> {
        let header = self.header();
        let base_mint = Pubkey::new_from_array(header.base_mint);
        let quote_mint = Pubkey::new_from_array(header.quote_mint);
        let program = |mint: &Pubkey| -> Result<Pubkey, PlanError> {
            let account = chain
                .account(mint)
                .map_err(|e| PlanError::Read(e.context("read a mint")))?
                .ok_or_else(|| PlanError::Refused(anyhow!("the mint {mint} is absent")))?;
            if !is_token_program(&account.owner) {
                return Err(PlanError::Refused(anyhow!(
                    "the mint {mint} is owned by {}, not a token program",
                    account.owner
                )));
            }
            Ok(account.owner)
        };
        Ok(Legs {
            base_mint,
            base_token_program: program(&base_mint)?,
            base_treasury: Pubkey::new_from_array(header.base_treasury),
            quote_mint,
            quote_token_program: program(&quote_mint)?,
            quote_treasury: Pubkey::new_from_array(header.quote_treasury),
        })
    }
}

/// The byte offset of a token account's `amount`, the same for SPL Token and
/// Token-2022.
const TOKEN_AMOUNT_AT: usize = 64;

/// The balance of the token account at `address`: `None` when it is absent,
/// refused when it does not decode as a token account.
pub fn token_balance(chain: &dyn Chain, address: &Pubkey) -> Result<Option<u64>, PlanError> {
    let Some(account) = chain
        .account(address)
        .map_err(|e| PlanError::Read(e.context("read a token account")))?
    else {
        return Ok(None);
    };
    let amount = account
        .data
        .get(TOKEN_AMOUNT_AT..TOKEN_AMOUNT_AT + 8)
        .filter(|_| is_token_program(&account.owner))
        .ok_or_else(|| PlanError::Refused(anyhow!("{address} is not a token account")))?;
    Ok(Some(u64::from_le_bytes(
        amount.try_into().expect("8 bytes"),
    )))
}

/// The state an admin vault setter's plan rests on: the sector, its vault
/// number and every flag and figure the setters read. A sector reused since
/// the plan, or any of these changed, makes the re-read refuse.
pub fn vault_state(idx: u32, vault: &Vault) -> Vec<u8> {
    let mut state = idx.to_le_bytes().to_vec();
    state.extend(vault.seq.get().to_le_bytes());
    state.extend(vault.leader);
    state.extend(vault.min_leader_share.get().to_le_bytes());
    state.extend([
        vault.frozen,
        vault.tombstoned,
        vault.allow_outside_depositors,
        vault.outside_deposits_approved,
    ]);
    state
}
