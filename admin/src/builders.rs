//! The instruction builders the admin-signed commands send, copied from the
//! existing cockpit's chain module rather than shared with it: thin wrappers
//! over the SDK's Codama-generated structs, whose field order is the
//! canonical account ordering, so each one's only job is to derive the right
//! PDA or token account for each field.
//!
//! Every program-instruction builder takes the [`Cluster`], because the program id is per
//! cluster: a PDA derived from the localnet id would point at localnet on
//! mainnet.

use crate::cluster::Cluster;
use dropset_sdk::cluster as sdk_cluster;
use dropset_sdk::instructions::{
    AddAdmin, AddAdminInstructionArgs, CreateMarket, CreateVault, CreateVaultInstructionArgs,
    FreezeVault, FreezeVaultInstructionArgs, RemoveAdmin, RemoveAdminInstructionArgs,
    SetAllowOutsideDepositors, SetAllowOutsideDepositorsInstructionArgs, SetMinLeaderShare,
    SetMinLeaderShareInstructionArgs, SetOutsideDepositsApproved,
    SetOutsideDepositsApprovedInstructionArgs,
};
use dropset_util::localnet::{
    associated_token_address, ATA_PROGRAM_ID, SPL_TOKEN_PROGRAM_ID, SYSTEM_PROGRAM_ID,
};
use solana_instruction::{AccountMeta, Instruction};
use solana_pubkey::Pubkey;

/// The program-created slabs' rent top-up, sent in the same transaction as
/// each create: the program's `init` under-funds a slab against a real
/// validator's post-execution rent check, which the cockpit's bootstrap and
/// the localnet harness work around the same way. The excess is reclaimed
/// when the slab is closed.
pub const RENT_TOPUP_LAMPORTS: u64 = 20_000_000;

/// Token-2022's program id: a mint it owns is a valid market leg.
pub const TOKEN_2022_PROGRAM_ID: Pubkey =
    solana_pubkey::pubkey!("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb");

/// The singleton registry PDA.
pub fn registry_pda(cluster: Cluster) -> Pubkey {
    sdk_cluster::registry_pda(&cluster.program_id()).0
}

/// The market PDA for a `(base, quote)` mint pair.
pub fn market_pda(cluster: Cluster, base: &Pubkey, quote: &Pubkey) -> Pubkey {
    sdk_cluster::market_pda(&cluster.program_id(), base, quote).0
}

fn event_authority(cluster: Cluster) -> Pubkey {
    sdk_cluster::event_authority(&cluster.program_id())
}

/// A System `transfer` of `lamports` from `from` (a signer) to `to`.
pub fn transfer_ix(from: &Pubkey, to: &Pubkey, lamports: u64) -> Instruction {
    let mut data = 2u32.to_le_bytes().to_vec();
    data.extend_from_slice(&lamports.to_le_bytes());
    Instruction::new_with_bytes(
        SYSTEM_PROGRAM_ID,
        &data,
        vec![AccountMeta::new(*from, true), AccountMeta::new(*to, false)],
    )
}

/// The fee-source account an admin create names: never read, since an
/// admin's fee is waived, but it must differ from the payer, because the
/// program rejects one key in two mutable slots. The payer's token account
/// for the fee mint is deterministic and distinct.
pub fn waived_fee_source(payer: &Pubkey, fee_mint: &Pubkey, fee_token_program: &Pubkey) -> Pubkey {
    associated_token_address(payer, fee_mint, fee_token_program)
}

/// `create_market` for a fresh `(base, quote)` pair, each mint under its own
/// token program; `fee_mint` / `fee_token_program` are the registry's
/// default fee config.
#[allow(clippy::too_many_arguments)]
pub fn create_market_ix(
    cluster: Cluster,
    payer: &Pubkey,
    base_mint: &Pubkey,
    base_token_program: &Pubkey,
    quote_mint: &Pubkey,
    quote_token_program: &Pubkey,
    fee_mint: &Pubkey,
    fee_token_program: &Pubkey,
) -> Instruction {
    let registry = registry_pda(cluster);
    let market = market_pda(cluster, base_mint, quote_mint);
    CreateMarket {
        payer: *payer,
        registry,
        base_mint: *base_mint,
        quote_mint: *quote_mint,
        base_token_program: *base_token_program,
        quote_token_program: *quote_token_program,
        market,
        base_treasury: associated_token_address(&market, base_mint, base_token_program),
        quote_treasury: associated_token_address(&market, quote_mint, quote_token_program),
        fee_mint: *fee_mint,
        fee_token_program: *fee_token_program,
        payer_fee_source: waived_fee_source(payer, fee_mint, fee_token_program),
        registry_fee_treasury: associated_token_address(&registry, fee_mint, fee_token_program),
        system_program: SYSTEM_PROGRAM_ID,
        associated_token_program: ATA_PROGRAM_ID,
    }
    .instruction(cluster.deployment())
}

/// The arguments of an admin `create_vault`.
pub struct NewVault<'a> {
    pub leader: Pubkey,
    pub quote_authority: Pubkey,
    pub perf_fee_rate: u32,
    pub name: &'a str,
}

/// `create_vault` on `market` on the admin path: `payer` passes the leader
/// as an override, its fee waived, and outside deposits start closed.
/// `fee_mint` / `fee_token_program` are the market's stamped fee config.
pub fn create_vault_ix(
    cluster: Cluster,
    payer: &Pubkey,
    market: &Pubkey,
    fee_mint: &Pubkey,
    fee_token_program: &Pubkey,
    vault: &NewVault,
) -> Instruction {
    let registry = registry_pda(cluster);
    CreateVault {
        payer: *payer,
        registry,
        market: *market,
        fee_mint: *fee_mint,
        fee_token_program: *fee_token_program,
        payer_fee_source: waived_fee_source(payer, fee_mint, fee_token_program),
        registry_fee_treasury: associated_token_address(&registry, fee_mint, fee_token_program),
        system_program: SYSTEM_PROGRAM_ID,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        CreateVaultInstructionArgs {
            perf_fee_rate: vault.perf_fee_rate,
            quote_authority: vault.quote_authority,
            allow_outside_depositors: false,
            leader_override: vault.leader,
            name: vault.name.to_string(),
        },
    )
}

/// `set_allow_outside_depositors`: the vault's `leader` (signer) sets its
/// half of the two-key outside-deposit gate.
pub fn set_allow_outside_depositors_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    vault_idx: u32,
    flag: bool,
) -> Instruction {
    SetAllowOutsideDepositors {
        signer: *leader,
        market: *market,
    }
    .instruction(
        cluster.deployment(),
        SetAllowOutsideDepositorsInstructionArgs { vault_idx, flag },
    )
}

/// `set_outside_deposits_approved`: a registry `admin` sets the protocol's
/// half of the gate, refused unless the sector still carries `expected_seq`.
pub fn set_outside_deposits_approved_ix(
    cluster: Cluster,
    admin: &Pubkey,
    market: &Pubkey,
    vault_idx: u32,
    expected_seq: u64,
    flag: bool,
) -> Instruction {
    SetOutsideDepositsApproved {
        admin: *admin,
        registry: registry_pda(cluster),
        market: *market,
    }
    .instruction(
        cluster.deployment(),
        SetOutsideDepositsApprovedInstructionArgs {
            vault_idx,
            expected_seq,
            flag,
        },
    )
}

/// `set_min_leader_share`: a registry `admin` sets the vault's floor, in
/// parts per million of total shares, pinned to `expected_seq`.
pub fn set_min_leader_share_ix(
    cluster: Cluster,
    admin: &Pubkey,
    market: &Pubkey,
    vault_idx: u32,
    expected_seq: u64,
    min_leader_share: u32,
) -> Instruction {
    SetMinLeaderShare {
        admin: *admin,
        registry: registry_pda(cluster),
        market: *market,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        SetMinLeaderShareInstructionArgs {
            vault_idx,
            expected_seq,
            min_leader_share,
        },
    )
}

/// `freeze_vault`: a registry `admin` freezes the vault, pinned to
/// `expected_seq`. There is no unfreeze.
pub fn freeze_vault_ix(
    cluster: Cluster,
    admin: &Pubkey,
    market: &Pubkey,
    vault_idx: u32,
    expected_seq: u64,
) -> Instruction {
    FreezeVault {
        admin: *admin,
        registry: registry_pda(cluster),
        market: *market,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        FreezeVaultInstructionArgs {
            vault_idx,
            expected_seq,
        },
    )
}

/// `add_admin`: a registry `admin` adds `new_admin`, paying the rent the
/// registry grows by.
pub fn add_admin_ix(cluster: Cluster, admin: &Pubkey, new_admin: &Pubkey) -> Instruction {
    AddAdmin {
        admin: *admin,
        registry: registry_pda(cluster),
        system_program: SYSTEM_PROGRAM_ID,
    }
    .instruction(
        cluster.deployment(),
        AddAdminInstructionArgs {
            new_admin: *new_admin,
        },
    )
}

/// `remove_admin`: a registry `admin` removes `target`, the freed rent
/// refunded to the signer.
pub fn remove_admin_ix(cluster: Cluster, admin: &Pubkey, target: &Pubkey) -> Instruction {
    RemoveAdmin {
        admin: *admin,
        registry: registry_pda(cluster),
    }
    .instruction(
        cluster.deployment(),
        RemoveAdminInstructionArgs { target: *target },
    )
}

/// Whether `owner` is a token program a market leg may use.
pub fn is_token_program(owner: &Pubkey) -> bool {
    *owner == SPL_TOKEN_PROGRAM_ID || *owner == TOKEN_2022_PROGRAM_ID
}
