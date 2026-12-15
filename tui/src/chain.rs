//! On-chain plumbing: PDA / ATA derivations, the bootstrap + teardown
//! instruction builders, mock-mint creation, and a sign-and-send helper.
//!
//! The instruction builders are thin wrappers over
//! [`dropset_sdk::instructions`] — the Codama-generated structs whose
//! field order *is* the canonical `AccountMeta` ordering (regenerated from
//! the same IDL as the on-chain program). So this module's only real job is
//! to derive the right PDA / ATA for each field; the ordering is inherited,
//! not re-asserted. The unit tests still pin the resulting metas against the
//! orderings in `programs/dropset/tests/common/fixture.rs` so a transposed
//! field (base where quote belongs) is caught at `cargo test`, not on chain.

use crate::cluster::Cluster;
use crate::job::Logger;
use anyhow::{Context, Result};
use dropset_sdk::cluster as sdk_cluster;
use dropset_sdk::instructions::{
    CloseMarket, CloseMarketTreasury, CloseRegistry, CloseRegistryFeeVault, CloseVault,
    CloseVaultInstructionArgs, CreateMarket, CreateVault, CreateVaultInstructionArgs,
    DepositLeader, DepositLeaderInstructionArgs, ForceWithdrawDepositor,
    ForceWithdrawDepositorInstructionArgs, ForceWithdrawLeader, ForceWithdrawLeaderInstructionArgs,
    Init, InitInstructionArgs, OverrideVaultName, OverrideVaultNameInstructionArgs,
    SetAllowOutsideDepositors, SetAllowOutsideDepositorsInstructionArgs, SetLeader,
    SetLeaderInstructionArgs, SetOutsideDepositsApproved,
    SetOutsideDepositsApprovedInstructionArgs, SetPerfFeeRate, SetPerfFeeRateInstructionArgs,
    SetVaultName, SetVaultNameInstructionArgs, Swap, SwapInstructionArgs, WithdrawLeader,
    WithdrawLeaderInstructionArgs,
};
use dropset_sdk::{SWAP_COMPUTE_UNIT_LIMIT, SWAP_HEAP_FRAME_BYTES};
use dropset_util::localnet::{create_ata_idempotent_ix, mint_to_ix};
use solana_client::rpc_client::RpcClient;
use solana_client::rpc_config::RpcSimulateTransactionConfig;
use solana_commitment_config::CommitmentConfig;
use solana_compute_budget_interface::ComputeBudgetInstruction;
use solana_instruction::{AccountMeta, Instruction};
use solana_keypair::Keypair;
use solana_loader_v3_interface::get_program_data_address;
use solana_message::Message;
use solana_pubkey::{pubkey, Pubkey};
use solana_signer::Signer;
use solana_transaction::Transaction;

// The SPL / ATA / System program-id consts and the ATA derivation are the
// shared localnet-host plumbing; re-exported so `chain::SPL_TOKEN_PROGRAM_ID`
// (etc.) and `chain::associated_token_address` keep resolving for the callers
// in this crate (e.g. `accounts.rs`).
pub use dropset_util::localnet::{
    associated_token_address, ATA_PROGRAM_ID, SPL_TOKEN_PROGRAM_ID, SYSTEM_PROGRAM_ID,
};

/// Clock sysvar — the `swap` instruction reads it for level-expiry checks.
pub const CLOCK_SYSVAR_ID: Pubkey = pubkey!("SysvarC1ock11111111111111111111111111111111");

/// $1,000 in 6-decimal atoms — the per-`CreateVault` fee stamped at `init`.
/// Mirrors `CREATE_MARKET_FEE_ATOMS` in the test fixture. Waived on the
/// admin path the TUI uses, so it never actually charges the wallet.
pub const CREATE_MARKET_FEE_ATOMS: u64 = 1_000 * 1_000_000;

/// $100,000 in USDC atoms — the mainnet per-`CreateVault` fee. Prohibitive by
/// design: admins are fee-waived, so this is the registration lock that keeps
/// strangers from opening vaults, and one who pays it is revenue rather than a
/// hazard. Adjustable after `init`.
pub const MAINNET_CREATE_FEE_ATOMS: u64 = 100_000 * 1_000_000;

/// The create fee `init` stamps on `cluster`.
pub fn create_fee_atoms(cluster: crate::cluster::Cluster) -> u64 {
    if cluster.is_mainnet() {
        MAINNET_CREATE_FEE_ATOMS
    } else {
        CREATE_MARKET_FEE_ATOMS
    }
}

/// SPL Token Mint account size (bytes).
const MINT_LEN: usize = 82;

/// Lamports the TUI pre-funds onto each program-created PDA (registry,
/// market) in the same transaction as its creation. anchor-v2 `init`
/// under-funds a `Slab` account against a real validator's post-execution
/// rent-exemption check — litesvm doesn't enforce that check, so the
/// program's tests never exercised it. Topping the account up in a trailing
/// `transfer` (the rent check runs once at end-of-transaction) carries it
/// over the rent floor. 0.02 SOL dwarfs the rent-exempt minimum of these
/// small accounts, so the result is exempt regardless of how little `init`
/// funded; the excess is reclaimed to the wallet at teardown. Interim
/// workaround pending a program-side fix to fund init rent correctly.
pub const RENT_TOPUP_LAMPORTS: u64 = 20_000_000;

/// Default perf-fee rate (ppm) for the bootstrap vault — 0, a plain vault.
const DEFAULT_PERF_FEE_RATE: u32 = 0;

// ── RPC ──────────────────────────────────────────────────────────────

/// An `RpcClient` at the `finalized` commitment, pointed at `url`. The
/// short request timeout keeps a poll issued while the validator is still
/// booting from stalling the synchronous event loop.
pub fn rpc(url: &str) -> RpcClient {
    RpcClient::new_with_timeout_and_commitment(
        url.to_string(),
        std::time::Duration::from_secs(2),
        CommitmentConfig::finalized(),
    )
}

/// The cluster's genesis hash, base58-encoded — its permanent identity, and
/// the only way to learn which chain an endpoint actually reaches (a URL
/// says where the socket goes, not what answers). Used by
/// [`crate::cluster`]'s guards; returned as a `String` so no caller needs the
/// `solana-hash` type.
pub fn genesis_hash(client: &RpcClient) -> Result<String> {
    Ok(client
        .get_genesis_hash()
        .map_err(described("get_genesis_hash"))?
        .to_string())
}

// ── PDA / ATA derivations ────────────────────────────────────────────
//
// Every derivation takes the `cluster`, because the program id is per
// cluster ([`Cluster::program_id`]): a PDA derived from the committed
// localnet id would silently point at localnet on mainnet. The SDK builders
// take the cluster's deployment for their own program-id slots, but the PDAs
// they are handed are the caller's to derive.

/// The singleton registry PDA — seeds `[b"registry"]`.
pub fn registry_pda(cluster: Cluster) -> Pubkey {
    sdk_cluster::registry_pda(&cluster.program_id()).0
}

/// The market PDA for a `(base, quote)` mint pair — seeds `[base, quote]`.
pub fn market_pda(cluster: Cluster, base: &Pubkey, quote: &Pubkey) -> Pubkey {
    sdk_cluster::market_pda(&cluster.program_id(), base, quote).0
}

/// A vault depositor's PDA — seeds `[b"vault_depositor", market, idx, owner]`.
pub fn vault_depositor_pda(
    cluster: Cluster,
    market: &Pubkey,
    vault_idx: u32,
    owner: &Pubkey,
) -> Pubkey {
    sdk_cluster::vault_depositor_pda(&cluster.program_id(), market, vault_idx, owner).0
}

/// The self-CPI event-authority PDA — seeds `[b"__event_authority"]`.
pub fn event_authority(cluster: Cluster) -> Pubkey {
    sdk_cluster::event_authority(&cluster.program_id())
}

/// The program's upgradeable-loader `ProgramData` PDA — read by `init` to
/// authenticate the upgrade authority.
pub fn program_data(cluster: Cluster) -> Pubkey {
    get_program_data_address(&cluster.program_id())
}

// ── Bootstrap instruction builders ───────────────────────────────────

/// `init` — create the registry, charging the per-`CreateVault` fee of
/// `fee_atoms` in `fee_mint`. `payer` is the genesis admin (must equal the
/// program's upgrade authority).
pub fn build_init_ix(
    cluster: Cluster,
    payer: &Pubkey,
    fee_mint: &Pubkey,
    fee_atoms: u64,
) -> Instruction {
    let registry = registry_pda(cluster);
    Init {
        payer: *payer,
        registry,
        program_data: program_data(cluster),
        fee_mint: *fee_mint,
        fee_vault: associated_token_address(&registry, fee_mint, &SPL_TOKEN_PROGRAM_ID),
        token_program: SPL_TOKEN_PROGRAM_ID,
        associated_token_program: ATA_PROGRAM_ID,
        system_program: SYSTEM_PROGRAM_ID,
    }
    .instruction(
        cluster.deployment(),
        InitInstructionArgs {
            genesis_admin: *payer,
            fee_atoms,
        },
    )
}

/// `create_market` for a fresh `(base, quote)` pair. `fee_mint` /
/// `fee_token_program` come from the registry's stamped default fee config;
/// `payer` (an admin) has its fee waived, so `fee_source` is never read —
/// but it must be a **distinct** account from `payer`, since anchor-v2
/// rejects the same key in two mutable slots
/// (`ConstraintDuplicateMutableAccount`).
pub fn build_create_market_ix(
    cluster: Cluster,
    payer: &Pubkey,
    fee_source: &Pubkey,
    base_mint: &Pubkey,
    quote_mint: &Pubkey,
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
        base_token_program: SPL_TOKEN_PROGRAM_ID,
        quote_token_program: SPL_TOKEN_PROGRAM_ID,
        market,
        base_treasury: associated_token_address(&market, base_mint, &SPL_TOKEN_PROGRAM_ID),
        quote_treasury: associated_token_address(&market, quote_mint, &SPL_TOKEN_PROGRAM_ID),
        fee_mint: *fee_mint,
        fee_token_program: *fee_token_program,
        payer_fee_source: *fee_source,
        registry_fee_treasury: associated_token_address(&registry, fee_mint, fee_token_program),
        system_program: SYSTEM_PROGRAM_ID,
        associated_token_program: ATA_PROGRAM_ID,
    }
    .instruction(cluster.deployment())
}

/// `create_vault` on `market` via the admin path (fee waived). The vault is
/// opened for a **distinct** `leader` (via `leader_override`), not the admin
/// `payer` — admin teardown's `force_withdraw_leader` lists the leader
/// alongside the admin signer, and anchor-v2 rejects the same key in two
/// slots when one is mutable. `fee_source` likewise must differ from
/// `payer`. `fee_mint` / `fee_token_program` are the market's stamped fee
/// config. `quote_authority` is set at creation, so the vault never sits
/// with it defaulted to the leader. `name` is the vault's display name —
/// the operator's, from the create prompt, or [`BOOTSTRAP_VAULT_NAME`] on
/// the bootstrap; empty means unset.
#[allow(clippy::too_many_arguments)]
pub fn build_create_vault_ix(
    cluster: Cluster,
    payer: &Pubkey,
    fee_source: &Pubkey,
    market: &Pubkey,
    fee_mint: &Pubkey,
    fee_token_program: &Pubkey,
    leader: &Pubkey,
    quote_authority: &Pubkey,
    name: &str,
) -> Instruction {
    let registry = registry_pda(cluster);
    CreateVault {
        payer: *payer,
        registry,
        market: *market,
        fee_mint: *fee_mint,
        fee_token_program: *fee_token_program,
        payer_fee_source: *fee_source,
        registry_fee_treasury: associated_token_address(&registry, fee_mint, fee_token_program),
        system_program: SYSTEM_PROGRAM_ID,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        CreateVaultInstructionArgs {
            perf_fee_rate: DEFAULT_PERF_FEE_RATE,
            quote_authority: *quote_authority,
            allow_outside_depositors: false,
            leader_override: *leader,
            name: name.to_string(),
        },
    )
}

/// `set_vault_name` — the vault's `leader` (signer) renames the vault at
/// sector `vault_idx` on `market`.
pub fn build_set_vault_name_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    vault_idx: u32,
    name: &str,
) -> Instruction {
    SetVaultName {
        signer: *leader,
        market: *market,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        SetVaultNameInstructionArgs {
            vault_idx,
            name: name.to_string(),
        },
    )
}

/// `override_vault_name` — a registry `admin` (signer) rewrites the name of
/// the vault at sector `vault_idx` on `market` and sets its lock. The
/// program refuses unless that sector still carries `expected_seq`, so a
/// vault closed and its sector reused since the caller's read is never
/// renamed by mistake.
pub fn build_override_vault_name_ix(
    cluster: Cluster,
    admin: &Pubkey,
    market: &Pubkey,
    vault_idx: u32,
    expected_seq: u64,
    name: &str,
    lock: bool,
) -> Instruction {
    OverrideVaultName {
        admin: *admin,
        registry: registry_pda(cluster),
        market: *market,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        OverrideVaultNameInstructionArgs {
            vault_idx,
            expected_seq,
            name: name.to_string(),
            lock,
        },
    )
}

/// `set_leader` — the vault's current `leader` (signer) hands the vault at
/// sector `vault_idx` on `market` to `new_leader`, which co-signs. The
/// depositor PDA the new leader would hold there rides along, for the
/// program to confirm it is uninitialized.
pub fn build_set_leader_ix(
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

/// `set_allow_outside_depositors` — the vault's `leader` (signer) sets its
/// half of the two-key outside-deposit gate on the vault at sector
/// `vault_idx`.
pub fn build_set_allow_outside_depositors_ix(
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

/// `set_outside_deposits_approved` — a registry `admin` (signer) sets the
/// protocol's half of the gate on the vault at sector `vault_idx`. The
/// program refuses unless that sector still carries `expected_seq`, so a
/// vault closed and its sector reused since the caller's read is never
/// approved by mistake.
pub fn build_set_outside_deposits_approved_ix(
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

/// The name the localnet bootstrap gives every vault it creates. Names are
/// unique per market, and the bootstrap opens one vault per market, so one
/// name serves the whole roster. It is not guaranteed free: a vault already
/// renamed to it fails this create with `VaultNameTaken`.
pub const BOOTSTRAP_VAULT_NAME: &str = "DASMAC";

/// `deposit_leader` — the vault's `leader` (signer) moves atoms from its own
/// ATAs into the market treasuries; the leader's ATAs must already hold the
/// legs (mint to them first). Two shapes, chosen by the program on the
/// vault's state: a **seeding** deposit into an empty vault takes both
/// `(base_in, quote_in)` as given (the bootstrap passes `max_* = *_in`); a
/// **top-up** takes exactly one leg and derives the other from the vault's
/// ratio, refusing when either final exceeds its `max_*_in` bound.
#[allow(clippy::too_many_arguments)]
pub fn build_deposit_leader_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    base_mint: &Pubkey,
    quote_mint: &Pubkey,
    base_treasury: &Pubkey,
    quote_treasury: &Pubkey,
    vault_idx: u32,
    (base_in, quote_in): (u64, u64),
    (max_base_in, max_quote_in): (u64, u64),
) -> Instruction {
    DepositLeader {
        signer: *leader,
        market: *market,
        base_mint: *base_mint,
        quote_mint: *quote_mint,
        base_token_program: SPL_TOKEN_PROGRAM_ID,
        quote_token_program: SPL_TOKEN_PROGRAM_ID,
        signer_base_ata: associated_token_address(leader, base_mint, &SPL_TOKEN_PROGRAM_ID),
        signer_quote_ata: associated_token_address(leader, quote_mint, &SPL_TOKEN_PROGRAM_ID),
        market_base_treasury: *base_treasury,
        market_quote_treasury: *quote_treasury,
        system_program: SYSTEM_PROGRAM_ID,
        associated_token_program: ATA_PROGRAM_ID,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        DepositLeaderInstructionArgs {
            vault_idx,
            base_in,
            quote_in,
            max_base_in,
            max_quote_in,
        },
    )
}

/// `withdraw_leader` — the vault's `leader` (signer) burns `shares_in` of
/// its own stake and receives the pro-rata `(base, quote)` basket into its
/// ATAs, which must already exist — the program does not create them (prepend
/// [`ata_with_create_ix`]'s idempotent create). `min_base_out` /
/// `min_quote_out` are the slippage floors. The leader-path counterpart to
/// [`build_force_withdraw_leader_ix`]: no admin, no registry account.
#[allow(clippy::too_many_arguments)]
pub fn build_withdraw_leader_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    base_mint: &Pubkey,
    quote_mint: &Pubkey,
    base_treasury: &Pubkey,
    quote_treasury: &Pubkey,
    vault_idx: u32,
    shares_in: u64,
    min_base_out: u64,
    min_quote_out: u64,
) -> Instruction {
    WithdrawLeader {
        signer: *leader,
        market: *market,
        base_mint: *base_mint,
        quote_mint: *quote_mint,
        base_token_program: SPL_TOKEN_PROGRAM_ID,
        quote_token_program: SPL_TOKEN_PROGRAM_ID,
        signer_base_ata: associated_token_address(leader, base_mint, &SPL_TOKEN_PROGRAM_ID),
        signer_quote_ata: associated_token_address(leader, quote_mint, &SPL_TOKEN_PROGRAM_ID),
        market_base_treasury: *base_treasury,
        market_quote_treasury: *quote_treasury,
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

/// `close_vault` — the vault's `leader` (signer) tombstones its vault: it
/// leaves the active list, so matching never visits it again, while its
/// sector, inventory and share ledger stay put for withdrawals. Permanent,
/// and it reclaims no rent — the account is the market's, not the vault's.
pub fn build_close_vault_ix(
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

/// `set_perf_fee_rate` — the vault's `leader` (signer) retunes its
/// performance fee to `rate_ppm`. The program realizes at the old rate first,
/// so fees accrued so far mint at the rate they accrued under.
pub fn build_set_perf_fee_rate_ix(
    cluster: Cluster,
    leader: &Pubkey,
    market: &Pubkey,
    vault_idx: u32,
    rate_ppm: u32,
) -> Instruction {
    SetPerfFeeRate {
        signer: *leader,
        market: *market,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        SetPerfFeeRateInstructionArgs {
            vault_idx,
            rate_ppm,
        },
    )
}

/// `swap` — a taker take against the market's live book. `side` is `0` for a
/// Buy (pays quote from `taker`'s quote ATA, receives base) or `1` for a Sell
/// (pays base, receives quote); `limit_price_bits` is the worst acceptable
/// fill (`Price::INFINITY` bits for a Buy / `Price::ZERO` for a Sell disables
/// the bound) and `min_out` the slippage floor. Used by the TUI's swap probe
/// to exercise — and measure the CU of — a real take against the seeded vault.
#[allow(clippy::too_many_arguments)]
pub fn build_swap_ix(
    cluster: Cluster,
    taker: &Pubkey,
    market: &Pubkey,
    base_mint: &Pubkey,
    quote_mint: &Pubkey,
    base_treasury: &Pubkey,
    quote_treasury: &Pubkey,
    side: u8,
    amount_in: u64,
    limit_price_bits: u32,
    min_out: u64,
) -> Instruction {
    Swap {
        taker: *taker,
        market: *market,
        base_mint: *base_mint,
        quote_mint: *quote_mint,
        base_token_program: SPL_TOKEN_PROGRAM_ID,
        quote_token_program: SPL_TOKEN_PROGRAM_ID,
        taker_base_ata: associated_token_address(taker, base_mint, &SPL_TOKEN_PROGRAM_ID),
        taker_quote_ata: associated_token_address(taker, quote_mint, &SPL_TOKEN_PROGRAM_ID),
        market_base_treasury: *base_treasury,
        market_quote_treasury: *quote_treasury,
        clock: CLOCK_SYSVAR_ID,
        // The probe is a direct take with no integrator, so the optional fee
        // group is absent and the two programs it would need ride along
        // inert. Keeping the probe fee-free also keeps its CU reading a clean
        // measurement of the matching engine rather than of a fee transfer.
        platform_fee_authority: None,
        platform_fee_ata: None,
        associated_token_program: ATA_PROGRAM_ID,
        system_program: SYSTEM_PROGRAM_ID,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        SwapInstructionArgs {
            side,
            amount_in,
            limit_price_bits,
            min_out,
            platform_fee_bps: 0,
        },
    )
}

/// The compute budget that leads the swap probe: a `RequestHeapFrame` of the
/// SDK's [`SWAP_HEAP_FRAME_BYTES`], then a `SetComputeUnitLimit` at its
/// [`SWAP_COMPUTE_UNIT_LIMIT`]. Without the limit a take over the 200k
/// default fails rather than reporting its cost, so the probe's CU reading
/// would stop at the case it most needs to show.
pub fn build_swap_compute_budget_ixs() -> [Instruction; 2] {
    [
        ComputeBudgetInstruction::request_heap_frame(SWAP_HEAP_FRAME_BYTES),
        ComputeBudgetInstruction::set_compute_unit_limit(SWAP_COMPUTE_UNIT_LIMIT),
    ]
}

// ── Teardown instruction builders ────────────────────────────────────

/// `force_withdraw_depositor` — admin drains `owner`'s position on
/// `vault_idx` and closes their PDA. Only used when a market has outside
/// depositors; the TUI's own bootstrap never creates one.
#[allow(clippy::too_many_arguments)]
pub fn build_force_withdraw_depositor_ix(
    cluster: Cluster,
    admin: &Pubkey,
    market: &Pubkey,
    base_mint: &Pubkey,
    quote_mint: &Pubkey,
    base_treasury: &Pubkey,
    quote_treasury: &Pubkey,
    vault_idx: u32,
    owner: &Pubkey,
) -> Instruction {
    let registry = registry_pda(cluster);
    let vault_depositor = vault_depositor_pda(cluster, market, vault_idx, owner);
    ForceWithdrawDepositor {
        admin: *admin,
        registry,
        market: *market,
        owner: *owner,
        vault_depositor,
        base_mint: *base_mint,
        quote_mint: *quote_mint,
        base_token_program: SPL_TOKEN_PROGRAM_ID,
        quote_token_program: SPL_TOKEN_PROGRAM_ID,
        owner_base_ata: associated_token_address(owner, base_mint, &SPL_TOKEN_PROGRAM_ID),
        owner_quote_ata: associated_token_address(owner, quote_mint, &SPL_TOKEN_PROGRAM_ID),
        market_base_treasury: *base_treasury,
        market_quote_treasury: *quote_treasury,
        associated_token_program: ATA_PROGRAM_ID,
        system_program: SYSTEM_PROGRAM_ID,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        ForceWithdrawDepositorInstructionArgs { vault_idx },
    )
}

/// `force_withdraw_leader` — admin drains `leader`'s stake on `vault_idx`,
/// reclaiming the sector to the free list on a full drain.
#[allow(clippy::too_many_arguments)]
pub fn build_force_withdraw_leader_ix(
    cluster: Cluster,
    admin: &Pubkey,
    market: &Pubkey,
    base_mint: &Pubkey,
    quote_mint: &Pubkey,
    base_treasury: &Pubkey,
    quote_treasury: &Pubkey,
    vault_idx: u32,
    leader: &Pubkey,
) -> Instruction {
    ForceWithdrawLeader {
        admin: *admin,
        registry: registry_pda(cluster),
        market: *market,
        leader: *leader,
        base_mint: *base_mint,
        quote_mint: *quote_mint,
        base_token_program: SPL_TOKEN_PROGRAM_ID,
        quote_token_program: SPL_TOKEN_PROGRAM_ID,
        leader_base_ata: associated_token_address(leader, base_mint, &SPL_TOKEN_PROGRAM_ID),
        leader_quote_ata: associated_token_address(leader, quote_mint, &SPL_TOKEN_PROGRAM_ID),
        market_base_treasury: *base_treasury,
        market_quote_treasury: *quote_treasury,
        associated_token_program: ATA_PROGRAM_ID,
        system_program: SYSTEM_PROGRAM_ID,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(
        cluster.deployment(),
        ForceWithdrawLeaderInstructionArgs { vault_idx },
    )
}

/// `close_market_treasury` — drain the leg's treasury ATA to
/// `token_recipient` (the accrued taker fee and any unsolicited transfer),
/// then close it, refunding its rent to `rent_recipient`. `token_recipient`
/// must be a token account for `mint`; the rent recipient is any address.
pub fn build_close_market_treasury_ix(
    cluster: Cluster,
    admin: &Pubkey,
    market: &Pubkey,
    mint: &Pubkey,
    treasury: &Pubkey,
    token_recipient: &Pubkey,
    rent_recipient: &Pubkey,
) -> Instruction {
    CloseMarketTreasury {
        admin: *admin,
        registry: registry_pda(cluster),
        market: *market,
        mint: *mint,
        token_program: SPL_TOKEN_PROGRAM_ID,
        treasury: *treasury,
        token_recipient: *token_recipient,
        rent_recipient: *rent_recipient,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(cluster.deployment())
}

/// `close_market` — close the market PDA + vault slab, refunding rent to
/// `rent_recipient` and decrementing `registry.market_count`.
pub fn build_close_market_ix(
    cluster: Cluster,
    admin: &Pubkey,
    market: &Pubkey,
    base_treasury: &Pubkey,
    quote_treasury: &Pubkey,
    rent_recipient: &Pubkey,
) -> Instruction {
    CloseMarket {
        admin: *admin,
        registry: registry_pda(cluster),
        market: *market,
        base_treasury: *base_treasury,
        quote_treasury: *quote_treasury,
        rent_recipient: *rent_recipient,
    }
    .instruction(cluster.deployment())
}

/// `close_registry_fee_vault` — drain the registry's fee ATA for
/// `(fee_mint, token_program)` to `token_recipient` (the collected
/// market-creation fees), then close it, refunding rent to `rent_recipient`.
pub fn build_close_registry_fee_vault_ix(
    cluster: Cluster,
    admin: &Pubkey,
    fee_mint: &Pubkey,
    fee_token_program: &Pubkey,
    token_recipient: &Pubkey,
    rent_recipient: &Pubkey,
) -> Instruction {
    let registry = registry_pda(cluster);
    CloseRegistryFeeVault {
        admin: *admin,
        registry,
        fee_mint: *fee_mint,
        token_program: *fee_token_program,
        fee_vault: associated_token_address(&registry, fee_mint, fee_token_program),
        token_recipient: *token_recipient,
        rent_recipient: *rent_recipient,
        event_authority: event_authority(cluster),
        program: cluster.program_id(),
    }
    .instruction(cluster.deployment())
}

/// `close_registry` — close the registry PDA, refunding rent to
/// `rent_recipient`. Rejected unless `market_count == 0`.
pub fn build_close_registry_ix(
    cluster: Cluster,
    admin: &Pubkey,
    rent_recipient: &Pubkey,
) -> Instruction {
    CloseRegistry {
        admin: *admin,
        registry: registry_pda(cluster),
        rent_recipient: *rent_recipient,
    }
    .instruction(cluster.deployment())
}

// ── Mock mint creation + send ────────────────────────────────────────

/// Create a 6-decimal SPL Token mint at a fresh random address owned by
/// `authority`. The registry fee mint uses this — its address is incidental
/// (read back from the registry), unlike the traded pair's fixed mints.
pub fn create_spl_mint(client: &RpcClient, authority: &dyn Signer) -> Result<Pubkey> {
    create_mint(client, authority, &Keypair::new(), 6)
}

/// Create an SPL Token mint at `mint`'s address with `decimals`, mint
/// authority `authority`. Ports the test fixture's `create_spl_mint`: a
/// `SystemProgram::CreateAccount` + `InitializeMint2` pair, signed by the
/// `mint` keypair alongside the funding `authority`. The explicit keypair +
/// decimals let the bootstrap mint the fixed, checked-in pair mints (a
/// `PairConfig`'s `MintSpec`) at their deterministic addresses.
pub fn create_mint(
    client: &RpcClient,
    authority: &dyn Signer,
    mint: &Keypair,
    decimals: u8,
) -> Result<Pubkey> {
    // Idempotent, like `create_ata_idempotent`: every FX market shares the one
    // fixed USDC quote mint (and a re-run after a partial bootstrap re-touches a
    // market's own mints), so a mint at this address can already exist. Creating
    // it again would fail with System "account already in use" (custom error
    // 0x0) — which aborted the multi-market bootstrap at the second market — so
    // reuse an existing mint rather than recreating it.
    if client
        .get_account_with_commitment(&mint.pubkey(), client.commitment())
        .map_err(described("mint account"))?
        .value
        .is_some()
    {
        return Ok(mint.pubkey());
    }

    let lamports = client
        .get_minimum_balance_for_rent_exemption(MINT_LEN)
        .map_err(described("rent for mint account"))?;

    // SystemProgram::CreateAccount (index 0): lamports, space, owner.
    let mut create_data = Vec::with_capacity(4 + 8 + 8 + 32);
    create_data.extend_from_slice(&0u32.to_le_bytes());
    create_data.extend_from_slice(&lamports.to_le_bytes());
    create_data.extend_from_slice(&(MINT_LEN as u64).to_le_bytes());
    create_data.extend_from_slice(&SPL_TOKEN_PROGRAM_ID.to_bytes());
    let create = Instruction::new_with_bytes(
        SYSTEM_PROGRAM_ID,
        &create_data,
        vec![
            AccountMeta::new(authority.pubkey(), true),
            AccountMeta::new(mint.pubkey(), true),
        ],
    );

    // InitializeMint2 (index 20): decimals, mint authority, no freeze.
    let mut mint_data = vec![20u8, decimals];
    mint_data.extend_from_slice(&authority.pubkey().to_bytes());
    mint_data.push(0);
    let init_mint = Instruction::new_with_bytes(
        SPL_TOKEN_PROGRAM_ID,
        &mint_data,
        vec![AccountMeta::new(mint.pubkey(), false)],
    );

    send(client, authority, &[authority, mint], &[create, init_mint]).context("create mint")?;
    Ok(mint.pubkey())
}

// ── Fresh existence reads ────────────────────────────────────────────

/// One account as a pre-flight check sees it: its owner program and data.
pub struct FreshAccount {
    pub owner: Pubkey,
    pub data: Vec<u8>,
}

/// Read `address` now, distinguishing an **absent** account (`Ok(None)`) from
/// a **failed read** (`Err`). `what` names the account in the error.
///
/// That distinction is the whole point. This crate's display readers fold a
/// failed RPC call into "not found", which is harmless for a pane that
/// re-polls in a second and exactly backwards for a pre-flight check: a
/// throttled endpoint would read as "nothing here yet" and green-light a
/// second create. A ceremony therefore refuses on `Err` rather than guessing.
///
/// The source error is dropped rather than chained, for the reason
/// [`crate::cluster::Cluster::verify_genesis`] gives: the RPC client's error
/// can carry the request URL, and a mainnet endpoint commonly embeds an API
/// key. A job's failure is printed to the log pane and the log file.
///
/// One residual this does not close: "fresh" means read at the client's
/// commitment *now*, with no minimum context slot. Within a job every check
/// runs on the same client right after the previous send confirmed, but behind
/// a load-balanced mainnet endpoint a **later** job's read can land on a node
/// that has not yet seen the earlier job's confirmed write, and read a vault
/// that exists as absent. The window is one node's lag between two operator
/// key presses; pinning `min_context_slot` to the last send's slot would close
/// it.
pub fn fetch_fresh(
    client: &RpcClient,
    address: &Pubkey,
    what: &str,
) -> Result<Option<FreshAccount>> {
    let response = client
        .get_account_with_commitment(address, client.commitment())
        .map_err(|_| {
            anyhow::anyhow!(
                "could not read the {what} ({address}) — refusing rather than treating \
                 a failed read as absent (the RPC error is withheld: it can carry the \
                 endpoint URL)"
            )
        })?;
    Ok(response.value.map(|a| FreshAccount {
        owner: a.owner,
        data: a.data,
    }))
}

/// Byte offset of `decimals` in an SPL Token `Mint`.
const MINT_DECIMALS_OFFSET: usize = 44;
/// Byte offset of `is_initialized` in an SPL Token `Mint`.
const MINT_IS_INITIALIZED_OFFSET: usize = 45;
/// Byte range of `amount` in an SPL Token `Account` (after `mint`, `owner`).
const TOKEN_AMOUNT_RANGE: std::ops::Range<usize> = 64..72;
/// Byte offset of `state` in an SPL Token `Account` (0 uninitialized,
/// 1 initialized, 2 frozen).
const TOKEN_STATE_OFFSET: usize = 108;
/// The `state` value of a usable (initialized, not frozen) token account.
const TOKEN_STATE_INITIALIZED: u8 = 1;

/// Confirm a real mint exists at `mint` as an initialized classic SPL Token
/// mint with `decimals`. Never creates anything — the mainnet ceremony's only
/// contact with a mint it does not own.
///
/// Classic SPL Token only, because the market path builds every instruction
/// against it (see `build_create_market_ix`); a Token-2022 mint here would fail
/// later and less clearly.
pub fn verify_mint(client: &RpcClient, mint: &Pubkey, decimals: u8) -> Result<()> {
    let account = fetch_fresh(client, mint, "mint")?.with_context(|| {
        format!("no account at {mint} — the mint does not exist on this cluster")
    })?;
    check_mint(&account, decimals).with_context(|| format!("mint {mint}"))
}

/// [`verify_mint`]'s decode, separated so it is testable without a chain.
fn check_mint(account: &FreshAccount, decimals: u8) -> Result<()> {
    if account.owner != SPL_TOKEN_PROGRAM_ID {
        anyhow::bail!("owned by {}, not the SPL Token program", account.owner);
    }
    if account.data.len() < MINT_LEN {
        anyhow::bail!("{} bytes, too short for a mint", account.data.len());
    }
    if account.data[MINT_IS_INITIALIZED_OFFSET] != 1 {
        anyhow::bail!("not initialized");
    }
    let seen = account.data[MINT_DECIMALS_OFFSET];
    if seen != decimals {
        anyhow::bail!("has {seen} decimals, the pair expects {decimals}");
    }
    Ok(())
}

/// `owner`'s spendable balance of `mint`, in atoms, from its classic SPL
/// associated token account — `0` when that account does not exist. A failed
/// read is an error, never a zero, and so is a **frozen** account: its balance
/// is real but cannot move, so counting it would pass a pre-check the transfer
/// then fails.
pub fn token_balance(client: &RpcClient, owner: &Pubkey, mint: &Pubkey) -> Result<u64> {
    let ata = associated_token_address(owner, mint, &SPL_TOKEN_PROGRAM_ID);
    match fetch_fresh(client, &ata, "token account")? {
        None => Ok(0),
        Some(account) => token_amount(&account).with_context(|| format!("token account {ata}")),
    }
}

/// [`token_balance`]'s decode, separated so it is testable without a chain.
fn token_amount(account: &FreshAccount) -> Result<u64> {
    if account.owner != SPL_TOKEN_PROGRAM_ID {
        anyhow::bail!("owned by {}, not the SPL Token program", account.owner);
    }
    let Some(bytes) = account.data.get(TOKEN_AMOUNT_RANGE) else {
        anyhow::bail!(
            "{} bytes, too short for a token account",
            account.data.len()
        );
    };
    match account.data.get(TOKEN_STATE_OFFSET) {
        Some(&TOKEN_STATE_INITIALIZED) => {}
        Some(2) => anyhow::bail!("frozen — its balance cannot move"),
        _ => anyhow::bail!("not an initialized token account"),
    }
    Ok(u64::from_le_bytes(bytes.try_into()?))
}

/// Mint `amount` atoms of `mint` to `ata` under the SPL Token program;
/// `authority` must be the mint authority. Used to fund the leader's ATAs
/// before the bootstrap's seed `deposit_leader`.
pub fn mint_to(
    client: &RpcClient,
    authority: &dyn Signer,
    mint: &Pubkey,
    ata: &Pubkey,
    amount: u64,
) -> Result<String> {
    let ix = mint_to_ix(&authority.pubkey(), mint, ata, amount);
    send(client, authority, &[authority], &[ix])
}

/// Create the associated token account for `(wallet, mint, SPL Token)`
/// idempotently (ATA program `CreateIdempotent`, index 1), paid by `payer`.
/// Returns the ATA address. Idempotent so a re-run after a partial bootstrap
/// doesn't fail on an ATA that already exists.
pub fn create_ata_idempotent(
    client: &RpcClient,
    payer: &dyn Signer,
    wallet: &Pubkey,
    mint: &Pubkey,
) -> Result<Pubkey> {
    let ata = associated_token_address(wallet, mint, &SPL_TOKEN_PROGRAM_ID);
    let ix = create_ata_idempotent_ix(&payer.pubkey(), wallet, mint, &SPL_TOKEN_PROGRAM_ID);
    send(client, payer, &[payer], &[ix]).context("create ATA")?;
    Ok(ata)
}

/// The `(ata, create_ix)` pair for `(wallet, mint, token_program)` — the same
/// idempotent `CreateIdempotent` as [`create_ata_idempotent`], but returned
/// rather than sent, for a caller that wants the create bundled into a larger
/// transaction. Teardown uses it to guarantee its drain destination exists in
/// the very transaction that drains to it, so the close can't fail on a
/// missing ATA and can't leave a stray one behind if it does fail.
///
/// The token program is a parameter because the registry's fee mint
/// carries its own (`registry.fee_token_program`) and deriving the address
/// under the wrong one yields an account the drain's `transfer_checked`
/// would reject. The market-leg callers pass SPL Token, matching the
/// hard-coded `token_program` in `build_close_market_treasury_ix` — the
/// TUI's market path is SPL-Token-only throughout, not program-agnostic.
pub fn ata_with_create_ix(
    payer: &Pubkey,
    wallet: &Pubkey,
    mint: &Pubkey,
    token_program: &Pubkey,
) -> (Pubkey, Instruction) {
    (
        associated_token_address(wallet, mint, token_program),
        create_ata_idempotent_ix(payer, wallet, mint, token_program),
    )
}

/// A System-program `transfer` of `lamports` from `from` (signer) to `to`.
/// Used to top up a freshly-`init`'d PDA over the rent floor — see
/// [`RENT_TOPUP_LAMPORTS`].
pub fn system_transfer_ix(from: &Pubkey, to: &Pubkey, lamports: u64) -> Instruction {
    let mut data = Vec::with_capacity(12);
    // System instruction index 2 = Transfer, then the u64 lamports.
    data.extend_from_slice(&2u32.to_le_bytes());
    data.extend_from_slice(&lamports.to_le_bytes());
    Instruction::new_with_bytes(
        SYSTEM_PROGRAM_ID,
        &data,
        vec![AccountMeta::new(*from, true), AccountMeta::new(*to, false)],
    )
}

/// How many times to place the airdrop request before giving up — enough to
/// outlast the faucet's burst rate-limit window, which is tightest in the first
/// moments after the validator starts (a launch-time pre-fund and an
/// auto-bootstrap deploy both hit it at once).
const AIRDROP_REQUEST_ATTEMPTS: usize = 5;
/// Backoff between airdrop-request attempts.
const AIRDROP_REQUEST_BACKOFF: std::time::Duration = std::time::Duration::from_secs(1);

/// Request `lamports` from the validator faucet for `to` and block until the
/// airdrop confirms (or time out after ~10s). Localnet only. The faucet
/// rate-limits a burst of requests, so the request itself is retried with a
/// backoff before giving up — every caller (deploy funding, the per-job
/// `ensure_funded`, the launch-time pre-fund) gets that resilience.
pub fn airdrop(client: &RpcClient, to: &Pubkey, lamports: u64) -> Result<()> {
    let mut attempt = 0;
    let sig = loop {
        match client.request_airdrop(to, lamports) {
            Ok(sig) => break sig,
            Err(e) => {
                attempt += 1;
                if attempt >= AIRDROP_REQUEST_ATTEMPTS {
                    return Err(anyhow::Error::new(e).context("request airdrop"));
                }
                std::thread::sleep(AIRDROP_REQUEST_BACKOFF);
            }
        }
    };
    for _ in 0..50 {
        if client.confirm_transaction(&sig).unwrap_or(false) {
            return Ok(());
        }
        std::thread::sleep(std::time::Duration::from_millis(200));
    }
    anyhow::bail!("airdrop did not confirm in time")
}

/// Sign `ixs` with `signers` (fee payer = `payer`) and send, confirming at
/// the client's commitment. Returns the transaction signature as a string.
///
/// On failure the error carries the program-log stream: a
/// `ClientError`'s `Display` drops the logs for a custom-program-error, so
/// we re-simulate the (already-signed) transaction to recover them — state
/// is unchanged after a failed send, so the simulation reproduces the same
/// error and logs.
pub fn send(
    client: &RpcClient,
    payer: &dyn Signer,
    signers: &[&dyn Signer],
    ixs: &[Instruction],
) -> Result<String> {
    let blockhash = client
        .get_latest_blockhash()
        .map_err(|e| anyhow::anyhow!("blockhash: {}", describe_rpc_error(&e)))?;
    let tx = Transaction::new_signed_with_payer(ixs, Some(&payer.pubkey()), signers, blockhash);
    match client.send_and_confirm_transaction(&tx) {
        Ok(sig) => Ok(sig.to_string()),
        Err(err) => {
            let logs = client
                .simulate_transaction(&tx)
                .ok()
                .and_then(|r| r.value.logs)
                .filter(|l| !l.is_empty())
                .map(|l| format!("\n{}", l.join("\n")))
                .unwrap_or_default();
            Err(anyhow::anyhow!("{}{logs}", describe_rpc_error(&err)))
        }
    }
}

/// A failed RPC call, described without the endpoint.
///
/// A transport-level failure (`Reqwest`, `Io`, `Middleware`) formats the
/// underlying HTTP error, whose text appends the full request URL — and a
/// mainnet endpoint commonly embeds an API key in it. Every send's error
/// reaches the log pane and the log file, so those kinds are reduced to a
/// fixed message, for the reason [`fetch_fresh`] gives. Errors the node itself
/// returned (an RPC error, a transaction or signing error) are the diagnostic
/// an operator needs, so they pass through, unless their text carries a URL at
/// all: the client wraps some transport failures as an RPC error (an account
/// read reports `AccountNotFound: … error sending request for url (…)`), so
/// the kind alone does not prove the text is URL-free.
pub fn describe_rpc_error(err: &solana_client::client_error::ClientError) -> String {
    use solana_client::client_error::ClientErrorKind as Kind;
    let text = err.to_string();
    let node_error = matches!(
        err.kind(),
        Kind::RpcError(_) | Kind::TransactionError(_) | Kind::SigningError(_)
    );
    if node_error && !text.contains("://") {
        return text;
    }
    "RPC transport error (detail withheld: it can carry the endpoint URL, which commonly \
     embeds a key)"
        .to_string()
}

/// A `map_err` adapter: a failed RPC call as `what: <description>`, through
/// [`describe_rpc_error`], so the raw client error never reaches an
/// `anyhow` chain (`.context` would keep it, and `{e:#}` prints it).
pub fn described(
    what: &str,
) -> impl Fn(solana_client::client_error::ClientError) -> anyhow::Error + '_ {
    move |e| anyhow::anyhow!("{what}: {}", describe_rpc_error(&e))
}

/// Like [`send`], but also reports the transaction's compute-unit cost — the
/// value the CU pane watches. The CU is read by simulating the transaction
/// against the same pre-state it will execute against, which is exact for these
/// deterministic instructions and needs no transaction-history RPC. The
/// simulation is unsigned, so measuring costs no signature — an agent-held key
/// prompts once per send, not twice. A `None` CU (simulation unavailable) still
/// sends and returns the signature, so a transient simulate failure never
/// blocks the operation.
pub fn send_measured(
    client: &RpcClient,
    payer: &dyn Signer,
    signers: &[&dyn Signer],
    ixs: &[Instruction],
) -> Result<(String, Option<u64>)> {
    let cu = measure_cu(client, &payer.pubkey(), ixs);
    let sig = send(client, payer, signers, ixs)?;
    Ok((sig, cu))
}

/// Send `ixs` as one transaction, log its signature under `label`, route the
/// measured CU to the CU pane (when available), and return the signature. The
/// one-stop send for operations whose per-instruction cost the TUI surfaces.
pub fn send_logged(
    client: &RpcClient,
    payer: &dyn Signer,
    signers: &[&dyn Signer],
    ixs: &[Instruction],
    label: &str,
    log: &Logger,
) -> Result<String> {
    let (sig, cu) = send_measured(client, payer, signers, ixs)?;
    log.log(format!("{label}: {sig}"));
    log.record(label, &[("signature", &sig)]);
    if let Some(units) = cu {
        log.cu(label.to_string(), units, sig.clone());
    }
    Ok(sig)
}

/// Simulate `ixs` (unsigned, against current state) purely to recover the
/// compute units consumed: the node skips signature verification and supplies
/// its own blockhash. Best-effort — any RPC hiccup yields `None`.
fn measure_cu(client: &RpcClient, payer: &Pubkey, ixs: &[Instruction]) -> Option<u64> {
    let tx = Transaction::new_unsigned(Message::new(ixs, Some(payer)));
    // The client's own commitment, as `simulate_transaction` used: left `None`,
    // the config resolves to finalized, which lags a send that depends on the
    // one just before it.
    let config = RpcSimulateTransactionConfig {
        sig_verify: false,
        replace_recent_blockhash: true,
        commitment: Some(client.commitment()),
        ..RpcSimulateTransactionConfig::default()
    };
    client
        .simulate_transaction_with_config(&tx, config)
        .ok()?
        .value
        .units_consumed
}

#[cfg(test)]
mod tests {
    use super::*;
    use dropset_sdk::cluster::DROPSET_MAINNET_ID;
    use dropset_sdk::DROPSET_ID;

    #[test]
    fn the_swap_compute_budget_uses_the_sdk_figures() {
        let [heap, limit] = build_swap_compute_budget_ixs();
        let budget = pubkey!("ComputeBudget111111111111111111111111111111");
        assert_eq!(heap.program_id, budget);
        // `RequestHeapFrame` is discriminant 1, then the bytes as a LE u32.
        let mut data = vec![1];
        data.extend_from_slice(&SWAP_HEAP_FRAME_BYTES.to_le_bytes());
        assert_eq!(heap.data, data);
        assert_eq!(limit.program_id, budget);
        // `SetComputeUnitLimit` is discriminant 2, then the units as a LE u32.
        let mut data = vec![2];
        data.extend_from_slice(&SWAP_COMPUTE_UNIT_LIMIT.to_le_bytes());
        assert_eq!(limit.data, data);
    }

    fn mint_account(owner: Pubkey, decimals: u8, initialized: bool) -> FreshAccount {
        let mut data = vec![0u8; MINT_LEN];
        data[MINT_DECIMALS_OFFSET] = decimals;
        data[MINT_IS_INITIALIZED_OFFSET] = u8::from(initialized);
        FreshAccount { owner, data }
    }

    #[test]
    fn check_mint_accepts_only_an_initialized_spl_mint_with_the_expected_decimals() {
        assert!(check_mint(&mint_account(SPL_TOKEN_PROGRAM_ID, 6, true), 6).is_ok());
        // Wrong decimals: the mis-scaling a typo'd roster entry would cause.
        assert!(check_mint(&mint_account(SPL_TOKEN_PROGRAM_ID, 9, true), 6).is_err());
        assert!(check_mint(&mint_account(SPL_TOKEN_PROGRAM_ID, 6, false), 6).is_err());
        // Any other owner — a Token-2022 mint, or not a mint at all.
        assert!(check_mint(&mint_account(Pubkey::new_unique(), 6, true), 6).is_err());
        let short = FreshAccount {
            owner: SPL_TOKEN_PROGRAM_ID,
            data: vec![0; 10],
        };
        assert!(check_mint(&short, 6).is_err());
    }

    #[test]
    fn token_amount_reads_the_amount_field_of_an_spl_token_account() {
        let mut data = vec![0u8; 165];
        data[TOKEN_AMOUNT_RANGE].copy_from_slice(&123_456u64.to_le_bytes());
        data[TOKEN_STATE_OFFSET] = TOKEN_STATE_INITIALIZED;
        let account = FreshAccount {
            owner: SPL_TOKEN_PROGRAM_ID,
            data,
        };
        assert_eq!(token_amount(&account).unwrap(), 123_456);
        let foreign = FreshAccount {
            owner: Pubkey::new_unique(),
            data: account.data.clone(),
        };
        assert!(token_amount(&foreign).is_err());
        // A frozen account's balance is real but cannot move — refused, so a
        // deposit pre-check never passes on funds the transfer then rejects.
        let mut frozen = account.data.clone();
        frozen[TOKEN_STATE_OFFSET] = 2;
        let frozen = FreshAccount {
            owner: SPL_TOKEN_PROGRAM_ID,
            data: frozen,
        };
        let msg = format!("{:#}", token_amount(&frozen).unwrap_err());
        assert!(msg.contains("frozen"), "{msg}");
    }

    #[test]
    fn a_failed_send_never_carries_the_endpoint_url() {
        // The key-bearing shape a paid mainnet provider hands out. A transport
        // failure's raw text appends the request URL, so the query string —
        // the key — would reach the log pane on every failed ceremony send.
        let client = rpc("http://127.0.0.1:1/?api-key=LeakedToken");
        let payer = Keypair::new();
        let err = send(&client, &payer, &[&payer], &[])
            .expect_err("an unreachable endpoint fails the send");
        let msg = format!("{err:#}");
        assert!(!msg.contains("LeakedToken"), "{msg}");
        assert!(!msg.contains("127.0.0.1"), "{msg}");
    }

    #[test]
    fn a_node_error_passes_through_unless_it_carries_a_url() {
        use solana_client::{client_error::ClientError, rpc_request::RpcError};
        let plain = ClientError::from(RpcError::ForUser("AccountNotFound: pubkey=X".into()));
        assert_eq!(describe_rpc_error(&plain), "AccountNotFound: pubkey=X");
        let wrapped = ClientError::from(RpcError::ForUser(
            "AccountNotFound: pubkey=X: error sending request for url \
             (https://rpc.example.com/?api-key=LeakedToken)"
                .into(),
        ));
        let msg = format!("{:#}", described("account")(wrapped));
        assert!(
            !msg.contains("LeakedToken") && !msg.contains("://"),
            "{msg}"
        );
        assert!(msg.starts_with("account: RPC transport error"), "{msg}");
    }

    #[test]
    fn fetch_fresh_reports_an_unreachable_endpoint_as_an_error_not_an_absence() {
        // The property every pre-flight refusal rests on: a dead endpoint must
        // not read as "nothing here", or a retry would create a second account.
        let client = rpc("http://127.0.0.1:1");
        let err = fetch_fresh(&client, &Pubkey::new_unique(), "registry")
            .err()
            .expect("an unreachable endpoint is an error");
        let msg = format!("{err:#}");
        assert!(msg.contains("refusing"), "{msg}");
        // And the URL never leaks into the message.
        assert!(!msg.contains("127.0.0.1"), "{msg}");
    }

    /// `(is_signer, is_writable)` tuples for an instruction's metas, paired
    /// with the pubkey — the shape the fixture's `AccountMeta` lists encode.
    fn metas(ix: &Instruction) -> Vec<(Pubkey, bool, bool)> {
        ix.accounts
            .iter()
            .map(|m| (m.pubkey, m.is_signer, m.is_writable))
            .collect()
    }

    /// The fixture orderings below are pinned on localnet, where the ids
    /// match `programs/dropset/tests/common/fixture.rs`.
    const L: Cluster = Cluster::Localnet;

    #[test]
    fn registry_pda_is_canonical() {
        assert_eq!(
            registry_pda(L),
            Pubkey::find_program_address(&[b"registry"], &DROPSET_ID).0
        );
        assert_eq!(
            registry_pda(Cluster::Mainnet),
            Pubkey::find_program_address(&[b"registry"], &DROPSET_MAINNET_ID).0
        );
    }

    /// Every builder, on mainnet: aimed at the mainnet id, and carrying no
    /// account derived from the localnet id — neither the id itself, nor its
    /// event authority, registry, `ProgramData` or the depositor PDA. (Market
    /// addresses are caller-supplied, never derived inside a builder.) A builder
    /// that derived one PDA from the committed constant would sign for
    /// localnet's address on mainnet.
    #[test]
    fn mainnet_builders_reference_only_the_mainnet_program() {
        let m = Cluster::Mainnet;
        let k = |n: u8| Pubkey::new_from_array([n; 32]);
        let (a, base, quote, mint) = (k(1), k(2), k(3), k(4));
        let market = market_pda(m, &base, &quote);
        let ixs = [
            build_init_ix(m, &a, &mint, 1),
            build_create_market_ix(m, &a, &k(5), &base, &quote, &mint, &SPL_TOKEN_PROGRAM_ID),
            build_create_vault_ix(
                m,
                &a,
                &k(5),
                &market,
                &mint,
                &SPL_TOKEN_PROGRAM_ID,
                &k(6),
                &k(7),
                "Desk",
            ),
            build_set_vault_name_ix(m, &k(6), &market, 0, "Desk"),
            build_override_vault_name_ix(m, &a, &market, 0, 1, "", true),
            build_set_leader_ix(m, &k(6), &k(9), &market, 0),
            build_deposit_leader_ix(
                m,
                &a,
                &market,
                &base,
                &quote,
                &k(7),
                &k(8),
                0,
                (1, 1),
                (1, 1),
            ),
            build_withdraw_leader_ix(m, &a, &market, &base, &quote, &k(7), &k(8), 0, 1, 0, 0),
            build_swap_ix(m, &a, &market, &base, &quote, &k(7), &k(8), 0, 1, 0, 0),
            build_force_withdraw_depositor_ix(
                m,
                &a,
                &market,
                &base,
                &quote,
                &k(7),
                &k(8),
                0,
                &k(9),
            ),
            build_force_withdraw_leader_ix(m, &a, &market, &base, &quote, &k(7), &k(8), 0, &k(9)),
            build_close_market_treasury_ix(m, &a, &market, &base, &k(7), &k(9), &a),
            build_close_market_ix(m, &a, &market, &k(7), &k(8), &a),
            build_close_registry_fee_vault_ix(m, &a, &mint, &SPL_TOKEN_PROGRAM_ID, &k(9), &a),
            build_close_registry_ix(m, &a, &a),
            build_set_allow_outside_depositors_ix(m, &k(6), &market, 0, true),
            build_set_outside_deposits_approved_ix(m, &a, &market, 0, 1, true),
        ];
        let localnet = [
            DROPSET_ID,
            event_authority(L),
            registry_pda(L),
            program_data(L),
            vault_depositor_pda(L, &market, 0, &k(9)),
        ];
        for ix in &ixs {
            assert_eq!(ix.program_id, DROPSET_MAINNET_ID);
            for meta in &ix.accounts {
                assert!(
                    !localnet.contains(&meta.pubkey),
                    "a mainnet instruction carries the localnet-derived {}",
                    meta.pubkey
                );
            }
        }
        // The emit_cpi pair is the mainnet one wherever a builder carries it.
        let swap = metas(&ixs[5]);
        assert!(swap.contains(&(event_authority(m), false, false)));
        assert!(swap.contains(&(DROPSET_MAINNET_ID, false, false)));
    }

    /// Pins the `init` account ordering against `fixture::init_ixn`:
    /// payer(signer,w) · registry(w) · program_data · fee_mint · fee_vault(w)
    /// · token_program · ata_program · system.
    #[test]
    fn init_ordering_matches_fixture() {
        let payer = Pubkey::new_unique();
        let fee_mint = Pubkey::new_unique();
        let registry = registry_pda(L);
        let fee_vault = associated_token_address(&registry, &fee_mint, &SPL_TOKEN_PROGRAM_ID);
        let ix = build_init_ix(L, &payer, &fee_mint, CREATE_MARKET_FEE_ATOMS);
        assert_eq!(ix.program_id, DROPSET_ID);
        assert_eq!(
            metas(&ix),
            vec![
                (payer, true, true),
                (registry, false, true),
                (program_data(L), false, false),
                (fee_mint, false, false),
                (fee_vault, false, true),
                (SPL_TOKEN_PROGRAM_ID, false, false),
                (ATA_PROGRAM_ID, false, false),
                (SYSTEM_PROGRAM_ID, false, false),
            ]
        );
    }

    #[test]
    fn mainnet_stamps_the_prohibitive_create_fee() {
        use crate::cluster::Cluster;
        assert_eq!(create_fee_atoms(Cluster::Localnet), CREATE_MARKET_FEE_ATOMS);
        assert_eq!(create_fee_atoms(Cluster::Mainnet), 100_000_000_000);
    }

    /// Pins the `create_market` ordering against `fixture::bootstrap`'s
    /// create-market ix — in particular that base/quote mints and
    /// treasuries are not transposed.
    #[test]
    fn create_market_ordering_matches_fixture() {
        let payer = Pubkey::new_unique();
        let fee_source = Pubkey::new_unique();
        let base = Pubkey::new_unique();
        let quote = Pubkey::new_unique();
        let fee_mint = Pubkey::new_unique();
        let registry = registry_pda(L);
        let market = market_pda(L, &base, &quote);
        let ix = build_create_market_ix(
            L,
            &payer,
            &fee_source,
            &base,
            &quote,
            &fee_mint,
            &SPL_TOKEN_PROGRAM_ID,
        );
        assert_eq!(
            metas(&ix),
            vec![
                (payer, true, true),
                (registry, false, true),
                (base, false, false),
                (quote, false, false),
                (SPL_TOKEN_PROGRAM_ID, false, false),
                (SPL_TOKEN_PROGRAM_ID, false, false),
                (market, false, true),
                (
                    associated_token_address(&market, &base, &SPL_TOKEN_PROGRAM_ID),
                    false,
                    true
                ),
                (
                    associated_token_address(&market, &quote, &SPL_TOKEN_PROGRAM_ID),
                    false,
                    true
                ),
                (fee_mint, false, false),
                (SPL_TOKEN_PROGRAM_ID, false, false),
                (fee_source, false, true),
                (
                    associated_token_address(&registry, &fee_mint, &SPL_TOKEN_PROGRAM_ID),
                    false,
                    true
                ),
                (SYSTEM_PROGRAM_ID, false, false),
                (ATA_PROGRAM_ID, false, false),
            ]
        );
        // The fee source must not alias the payer — anchor-v2 rejects the
        // same key in two mutable slots.
        assert_ne!(payer, fee_source);
    }

    /// Pins the `create_vault` ordering (admin path) against
    /// `fixture::create_vault_meta`, including the trailing
    /// event_authority · program self-CPI pair.
    #[test]
    fn create_vault_ordering_matches_fixture() {
        let payer = Pubkey::new_unique();
        let fee_source = Pubkey::new_unique();
        let market = Pubkey::new_unique();
        let fee_mint = Pubkey::new_unique();
        let leader = Pubkey::new_unique();
        let quote = Pubkey::new_unique();
        let registry = registry_pda(L);
        let ix = build_create_vault_ix(
            L,
            &payer,
            &fee_source,
            &market,
            &fee_mint,
            &SPL_TOKEN_PROGRAM_ID,
            &leader,
            &quote,
            "AUDD Desk",
        );
        // The quote authority is its own argument, never defaulted to the
        // leader, and each key sits in its own slot: the args run
        // `quote_authority`, the one-byte `allow_outside_depositors`, then
        // `leader_override`, so a swap of the two moves these offsets.
        let at = |k: &Pubkey| ix.data.windows(32).position(|w| w == k.as_ref());
        let (quote_at, leader_at) = (at(&quote).unwrap(), at(&leader).unwrap());
        assert_eq!(leader_at, quote_at + 33);
        // The caller's name closes the args as a length-prefixed string.
        assert!(ix.data.ends_with(b"\x09\0\0\0AUDD Desk"));
        assert_eq!(
            metas(&ix),
            vec![
                (payer, true, true),
                (registry, false, false),
                (market, false, true),
                (fee_mint, false, false),
                (SPL_TOKEN_PROGRAM_ID, false, false),
                (fee_source, false, true),
                (
                    associated_token_address(&registry, &fee_mint, &SPL_TOKEN_PROGRAM_ID),
                    false,
                    true
                ),
                (SYSTEM_PROGRAM_ID, false, false),
                (event_authority(L), false, false),
                (DROPSET_ID, false, false),
            ]
        );
        // Neither the fee source nor the leader may alias the admin payer.
        assert_ne!(payer, fee_source);
        assert_ne!(payer, leader);
    }

    /// The bootstrap name must pass the program's rules — the TUI's mirror
    /// of them, so a bad constant fails here rather than on every create.
    #[test]
    fn the_bootstrap_vault_name_is_valid() {
        crate::naming::validate(BOOTSTRAP_VAULT_NAME).unwrap();
        assert_eq!(BOOTSTRAP_VAULT_NAME, "DASMAC");
    }

    /// Pins `set_leader`'s ordering against the test fixture's: leader
    /// (signer) · new leader (signer) · market(w) · the new leader's
    /// depositor PDA on this sector · event authority · program.
    #[test]
    fn set_leader_ordering_matches_the_program() {
        let (leader, new_leader, market) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        let ix = build_set_leader_ix(L, &leader, &new_leader, &market, 3);
        assert_eq!(ix.program_id, DROPSET_ID);
        assert_eq!(
            metas(&ix),
            vec![
                (leader, true, false),
                (new_leader, true, false),
                (market, false, true),
                (
                    vault_depositor_pda(L, &market, 3, &new_leader),
                    false,
                    false
                ),
                (event_authority(L), false, false),
                (DROPSET_ID, false, false),
            ]
        );
        // Discriminator, then the u32 sector.
        assert_eq!(&ix.data[ix.data.len() - 4..], &[3, 0, 0, 0]);
    }

    /// Pins the two gate setters' orderings against the program's account
    /// structs: the leader setter is signer · market(w); the admin setter
    /// is admin(signer) · registry · market(w). Neither carries the event
    /// authority, since neither emits.
    #[test]
    fn outside_deposit_gate_orderings_match_the_program() {
        let (leader, admin, market) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        let ix = build_set_allow_outside_depositors_ix(L, &leader, &market, 3, true);
        assert_eq!(ix.program_id, DROPSET_ID);
        assert_eq!(
            metas(&ix),
            vec![(leader, true, false), (market, false, true)]
        );
        // Discriminator, then the u32 sector and the one-byte flag.
        assert_eq!(&ix.data[ix.data.len() - 5..], &[3, 0, 0, 0, 1]);
        let ix = build_set_outside_deposits_approved_ix(L, &admin, &market, 3, 7, false);
        assert_eq!(
            metas(&ix),
            vec![
                (admin, true, false),
                (registry_pda(L), false, false),
                (market, false, true),
            ]
        );
        // The u32 sector, the u64 expected seq, then the flag.
        assert_eq!(
            &ix.data[ix.data.len() - 13..],
            &[3, 0, 0, 0, 7, 0, 0, 0, 0, 0, 0, 0, 0]
        );
    }

    /// Pins the `deposit_leader` ordering against `fixture`'s
    /// `deposit_leader_as_meta` ix: leader(signer,w) · market(w) ·
    /// base_mint · quote_mint · base_tp · quote_tp · leader_base(w) ·
    /// leader_quote(w) · base_treasury(w) · quote_treasury(w) · system ·
    /// ata · event_authority · program — so a transposed base/quote leg or
    /// ATA/treasury slot is caught at `cargo test`.
    #[test]
    fn deposit_leader_ordering_matches_fixture() {
        let leader = Pubkey::new_unique();
        let market = Pubkey::new_unique();
        let base_mint = Pubkey::new_unique();
        let quote_mint = Pubkey::new_unique();
        let base_treasury = Pubkey::new_unique();
        let quote_treasury = Pubkey::new_unique();
        let ix = build_deposit_leader_ix(
            L,
            &leader,
            &market,
            &base_mint,
            &quote_mint,
            &base_treasury,
            &quote_treasury,
            0,
            (1_000, 2_000),
            (1_000, 2_000),
        );
        assert_eq!(
            metas(&ix),
            vec![
                (leader, true, true),
                (market, false, true),
                (base_mint, false, false),
                (quote_mint, false, false),
                (SPL_TOKEN_PROGRAM_ID, false, false),
                (SPL_TOKEN_PROGRAM_ID, false, false),
                (
                    associated_token_address(&leader, &base_mint, &SPL_TOKEN_PROGRAM_ID),
                    false,
                    true
                ),
                (
                    associated_token_address(&leader, &quote_mint, &SPL_TOKEN_PROGRAM_ID),
                    false,
                    true
                ),
                (base_treasury, false, true),
                (quote_treasury, false, true),
                (SYSTEM_PROGRAM_ID, false, false),
                (ATA_PROGRAM_ID, false, false),
                (event_authority(L), false, false),
                (DROPSET_ID, false, false),
            ]
        );
    }

    /// `withdraw_leader` metas: leader(s,w) · market(w) · base_mint ·
    /// quote_mint · base_tp · quote_tp · leader_base(w) · leader_quote(w) ·
    /// base_treasury(w) · quote_treasury(w) · ata · system ·
    /// event_authority · program — note ata precedes system here, the
    /// reverse of `deposit_leader`.
    #[test]
    fn withdraw_leader_ordering_matches_fixture() {
        let leader = Pubkey::new_unique();
        let market = Pubkey::new_unique();
        let base_mint = Pubkey::new_unique();
        let quote_mint = Pubkey::new_unique();
        let base_treasury = Pubkey::new_unique();
        let quote_treasury = Pubkey::new_unique();
        let ix = build_withdraw_leader_ix(
            L,
            &leader,
            &market,
            &base_mint,
            &quote_mint,
            &base_treasury,
            &quote_treasury,
            3,
            500,
            10,
            20,
        );
        assert_eq!(
            metas(&ix),
            vec![
                (leader, true, true),
                (market, false, true),
                (base_mint, false, false),
                (quote_mint, false, false),
                (SPL_TOKEN_PROGRAM_ID, false, false),
                (SPL_TOKEN_PROGRAM_ID, false, false),
                (
                    associated_token_address(&leader, &base_mint, &SPL_TOKEN_PROGRAM_ID),
                    false,
                    true
                ),
                (
                    associated_token_address(&leader, &quote_mint, &SPL_TOKEN_PROGRAM_ID),
                    false,
                    true
                ),
                (base_treasury, false, true),
                (quote_treasury, false, true),
                (ATA_PROGRAM_ID, false, false),
                (SYSTEM_PROGRAM_ID, false, false),
                (event_authority(L), false, false),
                (DROPSET_ID, false, false),
            ]
        );
        // Discriminator 11, then vault_idx · shares_in · min_base · min_quote.
        let mut data = vec![11u8];
        data.extend_from_slice(&3u32.to_le_bytes());
        data.extend_from_slice(&500u64.to_le_bytes());
        data.extend_from_slice(&10u64.to_le_bytes());
        data.extend_from_slice(&20u64.to_le_bytes());
        assert_eq!(ix.data, data);
    }
}
