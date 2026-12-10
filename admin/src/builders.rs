//! The instruction builders the commands send, copied from the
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
    AddAdmin, AddAdminInstructionArgs, CloseVault, CloseVaultInstructionArgs, CreateMarket,
    CreateVault, CreateVaultInstructionArgs, DepositLeader, DepositLeaderInstructionArgs,
    FreezeVault, FreezeVaultInstructionArgs, RemoveAdmin, RemoveAdminInstructionArgs,
    SetAllowOutsideDepositors, SetAllowOutsideDepositorsInstructionArgs, SetLeader,
    SetLeaderInstructionArgs, SetMinLeaderShare, SetMinLeaderShareInstructionArgs,
    SetOutsideDepositsApproved, SetOutsideDepositsApprovedInstructionArgs, SetQuoteAuthority,
    SetQuoteAuthorityInstructionArgs, WithdrawLeader, WithdrawLeaderInstructionArgs,
};
use dropset_util::localnet::{
    associated_token_address, create_ata_idempotent_ix, ATA_PROGRAM_ID, SPL_TOKEN_PROGRAM_ID,
    SYSTEM_PROGRAM_ID,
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

/// A vault depositor's PDA: seeds `[b"vault_depositor", market, idx, owner]`.
pub fn vault_depositor_pda(
    cluster: Cluster,
    market: &Pubkey,
    vault_idx: u32,
    owner: &Pubkey,
) -> Pubkey {
    sdk_cluster::vault_depositor_pda(&cluster.program_id(), market, vault_idx, owner).0
}

/// `set_leader`: the vault's `leader` hands it to `new_leader`, which
/// co-signs. The depositor PDA the new leader would hold rides along, for the
/// program to confirm it is uninitialized.
pub fn set_leader_ix(
    cluster: Cluster,
    leader: &Pubkey,
    new_leader: &Pubkey,
    market: &Pubkey,
    vault_idx: u32,
) -> Instruction {
    SetLeader {
        leader: *leader,
        new_leader: *new_leader,
        market: *market,
        new_leader_depositor: vault_depositor_pda(cluster, market, vault_idx, new_leader),
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(cluster.deployment(), SetLeaderInstructionArgs { vault_idx })
}

/// `set_quote_authority`: the vault's `leader` alone names a new quote
/// authority; the old quote key takes no part.
pub fn set_quote_authority_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    vault_idx: u32,
    new_authority: &Pubkey,
) -> Instruction {
    SetQuoteAuthority {
        signer: *leader,
        market: *market,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        SetQuoteAuthorityInstructionArgs {
            vault_idx,
            new_authority: *new_authority,
        },
    )
}

/// `close_vault`: the vault's `leader` tombstones it. Matching never visits
/// it again; its inventory and shares stay for withdrawals. Permanent.
pub fn close_vault_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    vault_idx: u32,
) -> Instruction {
    CloseVault {
        signer: *leader,
        market: *market,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        CloseVaultInstructionArgs { vault_idx },
    )
}

/// The market's two legs as a leader deposit or withdraw names them: each
/// mint with its token program, and the market's treasury for it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Legs {
    pub base_mint: Pubkey,
    pub base_token_program: Pubkey,
    pub base_treasury: Pubkey,
    pub quote_mint: Pubkey,
    pub quote_token_program: Pubkey,
    pub quote_treasury: Pubkey,
}

impl Legs {
    /// `owner`'s token accounts for the base and the quote mint.
    pub fn atas(&self, owner: &Pubkey) -> (Pubkey, Pubkey) {
        (
            associated_token_address(owner, &self.base_mint, &self.base_token_program),
            associated_token_address(owner, &self.quote_mint, &self.quote_token_program),
        )
    }
}

/// `deposit_leader` as a top-up: `quote_in` atoms of the quote leg, the
/// program deriving the base leg and refusing one above `max_base_in`. The
/// leader's token accounts must already hold both.
pub fn deposit_leader_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    legs: &Legs,
    vault_idx: u32,
    quote_in: u64,
    max_base_in: u64,
) -> Instruction {
    deposit_ix(
        cluster,
        leader,
        market,
        legs,
        DepositLeaderInstructionArgs {
            vault_idx,
            base_in: 0,
            quote_in,
            max_base_in,
            max_quote_in: quote_in,
        },
    )
}

/// `deposit_leader` with both legs as given: the seeding deposit into an
/// empty vault, which the localnet harness makes.
pub fn seed_leader_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    legs: &Legs,
    vault_idx: u32,
    (base_in, quote_in): (u64, u64),
) -> Instruction {
    deposit_ix(
        cluster,
        leader,
        market,
        legs,
        DepositLeaderInstructionArgs {
            vault_idx,
            base_in,
            quote_in,
            max_base_in: base_in,
            max_quote_in: quote_in,
        },
    )
}

fn deposit_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    legs: &Legs,
    args: DepositLeaderInstructionArgs,
) -> Instruction {
    let (base_ata, quote_ata) = legs.atas(leader);
    DepositLeader {
        signer: *leader,
        market: *market,
        base_mint: legs.base_mint,
        quote_mint: legs.quote_mint,
        base_token_program: legs.base_token_program,
        quote_token_program: legs.quote_token_program,
        signer_base_ata: base_ata,
        signer_quote_ata: quote_ata,
        market_base_treasury: legs.base_treasury,
        market_quote_treasury: legs.quote_treasury,
        system_program: SYSTEM_PROGRAM_ID,
        associated_token_program: ATA_PROGRAM_ID,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(cluster.deployment(), args)
}

/// `withdraw_leader`: the vault's `leader` burns `shares_in` of its stake for
/// the pro-rata basket, refused below either floor. The program creates
/// neither of the leader's token accounts, so [`leader_ata_creates`] rides in
/// front.
pub fn withdraw_leader_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    legs: &Legs,
    vault_idx: u32,
    shares_in: u64,
    (min_base_out, min_quote_out): (u64, u64),
) -> Instruction {
    let (base_ata, quote_ata) = legs.atas(leader);
    WithdrawLeader {
        signer: *leader,
        market: *market,
        base_mint: legs.base_mint,
        quote_mint: legs.quote_mint,
        base_token_program: legs.base_token_program,
        quote_token_program: legs.quote_token_program,
        signer_base_ata: base_ata,
        signer_quote_ata: quote_ata,
        market_base_treasury: legs.base_treasury,
        market_quote_treasury: legs.quote_treasury,
        associated_token_program: ATA_PROGRAM_ID,
        system_program: SYSTEM_PROGRAM_ID,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        WithdrawLeaderInstructionArgs {
            vault_idx,
            shares_in,
            min_base_out,
            min_quote_out,
        },
    )
}

/// The idempotent creates of `leader`'s two token accounts, the leader paying.
pub fn leader_ata_creates(leader: &Pubkey, legs: &Legs) -> Vec<Instruction> {
    vec![
        create_ata_idempotent_ix(leader, leader, &legs.base_mint, &legs.base_token_program),
        create_ata_idempotent_ix(leader, leader, &legs.quote_mint, &legs.quote_token_program),
    ]
}

/// Whether `owner` is a token program a market leg may use.
pub fn is_token_program(owner: &Pubkey) -> bool {
    *owner == SPL_TOKEN_PROGRAM_ID || *owner == TOKEN_2022_PROGRAM_ID
}
