//! The registry read every admin command's plan rests on: its default fee
//! config, its per-market vault cap and its admin set.

use crate::builders::registry_pda;
use crate::chain::Chain;
use crate::config::Config;
use crate::shell::PlanError;
use anyhow::anyhow;
use dropset_sdk::accounts::{RegistryHeader, REGISTRY_HEADER_DISCRIMINATOR};
use solana_pubkey::Pubkey;

/// The registry as one read found it.
pub struct RegistryRead {
    pub address: Pubkey,
    pub header: RegistryHeader,
    pub admins: Vec<Pubkey>,
}

impl RegistryRead {
    /// Read the registry: refused when it is absent, owned by another
    /// program, or does not decode.
    pub fn read(config: &Config, chain: &dyn Chain) -> Result<Self, PlanError> {
        let address = registry_pda(config.cluster);
        let account = chain
            .account(&address)
            .map_err(|e| PlanError::Read(e.context("read the registry")))?
            .ok_or_else(|| {
                PlanError::Refused(anyhow!(
                    "no registry at {address} on {}",
                    config.cluster.label()
                ))
            })?;
        if account.owner != config.cluster.program_id() {
            return Err(PlanError::Refused(anyhow!(
                "{address} is owned by {}, not the Dropset program",
                account.owner
            )));
        }
        let undecodable = || PlanError::Refused(anyhow!("{address} does not decode as a registry"));
        let header = account
            .data
            .get(..RegistryHeader::LEN)
            .and_then(|head| RegistryHeader::from_bytes(head).ok())
            .filter(|h| h.discriminator == REGISTRY_HEADER_DISCRIMINATOR)
            .ok_or_else(undecodable)?;
        let admins = decode_admins(&account.data).ok_or_else(undecodable)?;
        Ok(Self {
            address,
            header,
            admins,
        })
    }

    /// Read the registry and refuse unless the configured admin key is in
    /// its admin set: the program would reject its signature.
    pub fn read_as_admin(config: &Config, chain: &dyn Chain) -> Result<Self, PlanError> {
        let registry = Self::read(config, chain)?;
        registry.require_admin(config)?;
        Ok(registry)
    }

    /// Refuse unless the configured admin key is in the admin set.
    pub fn require_admin(&self, config: &Config) -> Result<(), PlanError> {
        if !self.admins.contains(&config.admin) {
            return Err(PlanError::Refused(anyhow!(
                "the configured admin key {} is not in the registry's admin set",
                config.admin
            )));
        }
        Ok(())
    }

    /// The admin set's bytes, for a plan's state fingerprint.
    pub fn admin_bytes(&self) -> Vec<u8> {
        self.admins.iter().flat_map(|a| a.to_bytes()).collect()
    }
}

/// The admin keys in a registry account's data: the header, then the slab
/// tail — a `u32` count and that many keys. `None` when it is too short.
pub fn decode_admins(data: &[u8]) -> Option<Vec<Pubkey>> {
    let tail = RegistryHeader::LEN;
    let n = u32::from_le_bytes(data.get(tail..tail + 4)?.try_into().ok()?) as usize;
    let keys = data.get(tail + 4..tail + 4 + n.checked_mul(32)?)?;
    Some(
        keys.as_chunks::<32>()
            .0
            .iter()
            .map(|k| Pubkey::new_from_array(*k))
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decode_admins_reads_the_counted_tail_and_refuses_a_short_account() {
        let (a, b) = (Pubkey::new_unique(), Pubkey::new_unique());
        let mut data = vec![0u8; RegistryHeader::LEN];
        data.extend_from_slice(&2u32.to_le_bytes());
        data.extend_from_slice(a.as_ref());
        data.extend_from_slice(b.as_ref());
        data.extend_from_slice(&[7u8; 32]);
        assert_eq!(decode_admins(&data).unwrap(), vec![a, b]);
        assert!(decode_admins(&data[..RegistryHeader::LEN + 2]).is_none());
        assert!(decode_admins(&data[..RegistryHeader::LEN + 4 + 40]).is_none());
    }
}
