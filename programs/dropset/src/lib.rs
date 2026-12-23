#![cfg_attr(
    all(target_os = "solana", feature = "asm-entrypoint"),
    feature(asm_experimental_arch)
)]

use anchor_lang::prelude::*;

pub mod asm_offsets;
mod errors;
mod events;
mod instructions;
mod state;

pub use errors::*;
pub use events::*;
use instructions::*;
pub use state::*;

// The `Price` codec lives in the solana-free `dropset-math-core` crate
// (interface/sdk.md § SDK) so the on-chain engine, the Rust SDK, and the WASM
// client all share one implementation. Re-exported at the crate root so
// existing `crate::Price` paths keep resolving.
pub use dropset_math_core::Price;

// The two expiry clock domains, likewise shared: the engine and the
// off-chain mirror both measure level life against a slot datum and a
// wall datum, and these `repr(transparent)` newtypes are what keep the
// two from being handed to each other's half of the gate. Layout- and
// IDL-invisible — the stored fields keep their `PodU32`s and hand these
// out through typed accessors (see `state::market::layout`).
pub use dropset_math_core::clock::{self, SlotSpan, SlotTime, WallSpan, WallTime};

// The program id is per cluster: localnet keeps the committed vanity key
// (`keys/AAAA.json`), and the `mainnet` feature selects the mainnet key,
// whose public half is `keys/dropset-mainnet.pubkey` (the SDK's
// `tests/program_id.rs` pins this literal, that file and its constant).
// The localnet declaration must stay FIRST: `anchor keys sync` and
// anchor's pre-build id check read only the first `declare_id!` in this
// file, so this order is what keeps them comparing against
// `keys/AAAA.json` and leaving the mainnet literal alone.
#[cfg(not(feature = "mainnet"))]
declare_id!("AAAAz3pYUMwhX1bsEtPx9LSWYbpRM8qrFaQgmKVX6oiV");
#[cfg(feature = "mainnet")]
declare_id!("eBookZxYPxRsgi48cYW6wCaaae3XKe2ezsSfA8aVoLT");

// Link the hand-written sBPF entrypoint (`src/asm/entrypoint.s`, expanded
// into `$OUT_DIR/combined.s` by `build.rs`). It short-circuits the two
// quote-write discriminators (`set_reference_price`,
// `set_liquidity_profile`) and `call`s `__anchor_dispatch` — emitted by
// `#[program]` under the crate's `no-entrypoint` feature — for everything
// else. `no-entrypoint` also drops Anchor's allocator / panic
// handler, so they are reinstated at the bottom of this file.
#[cfg(all(target_os = "solana", feature = "asm-entrypoint"))]
anchor_asm_v2_runtime::include_asm!();

#[program]
pub mod dropset {
    use super::*;

    #[discrim = 0]
    #[access_control(ctx.accounts.verify_upgrade_authority(ctx.program_id))]
    pub fn init(ctx: &mut Context<Init>, genesis_admin: Address, fee_atoms: u64) -> Result<()> {
        ctx.accounts
            .init(ctx.bumps.registry, genesis_admin, fee_atoms)
    }

    #[discrim = 1]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn add_admin(ctx: &mut Context<AddAdmin>, new_admin: Address) -> Result<()> {
        ctx.accounts.add_admin(new_admin)
    }

    #[discrim = 2]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn remove_admin(ctx: &mut Context<RemoveAdmin>, target: Address) -> Result<()> {
        ctx.accounts.remove_admin(target)
    }

    #[discrim = 3]
    pub fn create_market(ctx: &mut Context<CreateMarket>) -> Result<()> {
        ctx.accounts.create_market(ctx.bumps.market)
    }

    #[discrim = 4]
    pub fn create_vault(
        ctx: &mut Context<CreateVault>,
        perf_fee_rate: u32,
        quote_authority: Address,
        allow_outside_depositors: bool,
        leader_override: Address,
        name: String,
    ) -> Result<()> {
        let event = ctx.accounts.create_vault(
            perf_fee_rate,
            quote_authority,
            allow_outside_depositors,
            leader_override,
            name,
        )?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 5]
    pub fn set_reference_price(
        ctx: &mut Context<SetReferencePrice>,
        vault_idx: u32,
        price_bits: u32,
        quote_slot: u32,
        quote_unix: u32,
    ) -> Result<()> {
        ctx.accounts
            .set_reference_price(vault_idx, price_bits, quote_slot, quote_unix)
    }

    #[discrim = 6]
    pub fn set_liquidity_profile(
        ctx: &mut Context<SetLiquidityProfile>,
        vault_idx: u32,
        profile_bytes: [u8; PROFILE_BYTES],
    ) -> Result<()> {
        ctx.accounts.set_liquidity_profile(vault_idx, profile_bytes)
    }

    #[discrim = 7]
    pub fn deposit(
        ctx: &mut Context<Deposit>,
        vault_idx: u32,
        base_in: u64,
        quote_in: u64,
        max_base_in: u64,
        max_quote_in: u64,
    ) -> Result<()> {
        let (realize_event, deposit_event) = ctx.accounts.deposit(
            vault_idx,
            base_in,
            quote_in,
            max_base_in,
            max_quote_in,
            ctx.bumps.vault_depositor,
        )?;
        if let Some(re) = realize_event {
            emit_cpi!(re, &mut EventCpiBytes::new());
        }
        emit_cpi!(deposit_event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 8]
    pub fn withdraw(
        ctx: &mut Context<Withdraw>,
        vault_idx: u32,
        shares_in: u64,
        min_base_out: u64,
        min_quote_out: u64,
    ) -> Result<()> {
        let (realize_event, withdraw_event) =
            ctx.accounts
                .withdraw(vault_idx, shares_in, min_base_out, min_quote_out)?;
        if let Some(re) = realize_event {
            emit_cpi!(re, &mut EventCpiBytes::new());
        }
        emit_cpi!(withdraw_event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 9]
    pub fn swap(
        ctx: &mut Context<Swap>,
        side: u8,
        amount_in: u64,
        limit_price_bits: u32,
        min_out: u64,
        platform_fee_bps: u16,
    ) -> Result<()> {
        let (filled, platform_fee_event) =
            ctx.accounts
                .swap(side, amount_in, limit_price_bits, min_out, platform_fee_bps)?;
        // Per the architecture spec § Events and emission →
        // Granularity: every leg is recorded, never truncated. The
        // matching engine accumulates a compact record per leg and we
        // build each `FillEvent` from it here, one at a time, right
        // before `emit_cpi!`, so the walk never buffers whole events. The
        // one-argument form writes the event into a stack buffer the
        // bytemuck event sizes exactly; it measured cheaper than the
        // storage form. When the
        // swap soft-reverts (achievable output below `min_out`), no
        // legs are returned — the loop emits nothing and the
        // instruction returns Ok so the surrounding tx can survive.
        for leg in &filled {
            let ev = ctx.accounts.fill_event(leg, side)?;
            emit_cpi!(ev);
        }
        // At most one platform-fee record per swap, emitted after the fills
        // it was skimmed from. `None` on the no-integrator path, on a
        // soft-revert, and when the declared rate rounds to zero atoms.
        if let Some(ev) = platform_fee_event {
            emit_cpi!(ev, &mut EventCpiBytes::new());
        }
        Ok(())
    }

    #[discrim = 10]
    pub fn deposit_leader(
        ctx: &mut Context<DepositLeader>,
        vault_idx: u32,
        base_in: u64,
        quote_in: u64,
        max_base_in: u64,
        max_quote_in: u64,
    ) -> Result<()> {
        let (realize_event, deposit_event) =
            ctx.accounts
                .deposit_leader(vault_idx, base_in, quote_in, max_base_in, max_quote_in)?;
        if let Some(re) = realize_event {
            emit_cpi!(re, &mut EventCpiBytes::new());
        }
        emit_cpi!(deposit_event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 11]
    pub fn withdraw_leader(
        ctx: &mut Context<WithdrawLeader>,
        vault_idx: u32,
        shares_in: u64,
        min_base_out: u64,
        min_quote_out: u64,
    ) -> Result<()> {
        let (realize_event, withdraw_event) =
            ctx.accounts
                .withdraw_leader(vault_idx, shares_in, min_base_out, min_quote_out)?;
        if let Some(re) = realize_event {
            emit_cpi!(re, &mut EventCpiBytes::new());
        }
        emit_cpi!(withdraw_event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 12]
    pub fn set_allow_outside_depositors(
        ctx: &mut Context<SetAllowOutsideDepositors>,
        vault_idx: u32,
        flag: bool,
    ) -> Result<()> {
        ctx.accounts.set_allow_outside_depositors(vault_idx, flag)
    }

    #[discrim = 13]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn set_outside_deposits_approved(
        ctx: &mut Context<SetOutsideDepositsApproved>,
        vault_idx: u32,
        expected_seq: u64,
        flag: bool,
    ) -> Result<()> {
        ctx.accounts
            .set_outside_deposits_approved(vault_idx, expected_seq, flag)
    }

    #[discrim = 14]
    pub fn close_vault(ctx: &mut Context<CloseVault>, vault_idx: u32) -> Result<()> {
        let event = ctx.accounts.close_vault(vault_idx)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 15]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn freeze_vault(
        ctx: &mut Context<FreezeVault>,
        vault_idx: u32,
        expected_seq: u64,
    ) -> Result<()> {
        let event = ctx.accounts.freeze_vault(vault_idx, expected_seq)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    // ── Teardown surface ─────────────────────────────────────────────
    // Always wired into the program, but each handler short-circuits to
    // `DropsetError::TeardownDisabled` unless the `admin-teardown`
    // feature is on. The feature is on for testnet / early-mainnet
    // builds and off for the final immutable deploy, which keeps the
    // instructions present-but-inert there. anchor v2's `#[program]`
    // macro doesn't propagate `#[cfg]` onto its generated dispatch glue,
    // so a per-instruction compile-out isn't available — this runtime
    // guard is the supported alternative. See the architecture spec,
    // § Account lifecycle and rent reclamation.
    //
    // The shared registry-admin gate (`require_registry_admin`) runs at
    // the top of the feature-on arm rather than from an `#[access_control]`
    // attribute like the always-on admin levers below: `#[access_control]`
    // prepends its check unconditionally and can't be `#[cfg]`-gated, so
    // firing it ahead of the disabled-build short-circuit would leak
    // `Unauthorized` to a non-admin on a build where every caller is meant
    // to see `TeardownDisabled`. Gating in-arm keeps that surface inert.

    #[discrim = 16]
    pub fn force_withdraw_depositor(
        ctx: &mut Context<ForceWithdrawDepositor>,
        vault_idx: u32,
    ) -> Result<()> {
        #[cfg(not(feature = "admin-teardown"))]
        {
            let _ = (&ctx, vault_idx);
            Err(DropsetError::TeardownDisabled.into())
        }
        #[cfg(feature = "admin-teardown")]
        {
            require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin)?;
            let (realize_event, withdraw_event) =
                ctx.accounts.force_withdraw_depositor(vault_idx)?;
            if let Some(re) = realize_event {
                emit_cpi!(re, &mut EventCpiBytes::new());
            }
            emit_cpi!(withdraw_event, &mut EventCpiBytes::new());
            Ok(())
        }
    }

    #[discrim = 17]
    pub fn force_withdraw_leader(
        ctx: &mut Context<ForceWithdrawLeader>,
        vault_idx: u32,
    ) -> Result<()> {
        #[cfg(not(feature = "admin-teardown"))]
        {
            let _ = (&ctx, vault_idx);
            Err(DropsetError::TeardownDisabled.into())
        }
        #[cfg(feature = "admin-teardown")]
        {
            require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin)?;
            let (realize_event, withdraw_event) = ctx.accounts.force_withdraw_leader(vault_idx)?;
            if let Some(re) = realize_event {
                emit_cpi!(re, &mut EventCpiBytes::new());
            }
            emit_cpi!(withdraw_event, &mut EventCpiBytes::new());
            Ok(())
        }
    }

    #[discrim = 18]
    pub fn close_market_treasury(ctx: &mut Context<CloseMarketTreasury>) -> Result<()> {
        #[cfg(not(feature = "admin-teardown"))]
        {
            let _ = &ctx;
            Err(DropsetError::TeardownDisabled.into())
        }
        #[cfg(feature = "admin-teardown")]
        {
            require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin)?;
            let event = ctx.accounts.close_market_treasury()?;
            emit_cpi!(event, &mut EventCpiBytes::new());
            Ok(())
        }
    }

    #[discrim = 19]
    pub fn close_market(ctx: &mut Context<CloseMarket>) -> Result<()> {
        #[cfg(not(feature = "admin-teardown"))]
        {
            let _ = &ctx;
            Err(DropsetError::TeardownDisabled.into())
        }
        #[cfg(feature = "admin-teardown")]
        {
            require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin)?;
            ctx.accounts.close_market()
        }
    }

    #[discrim = 20]
    pub fn close_registry_fee_vault(ctx: &mut Context<CloseRegistryFeeVault>) -> Result<()> {
        #[cfg(not(feature = "admin-teardown"))]
        {
            let _ = &ctx;
            Err(DropsetError::TeardownDisabled.into())
        }
        #[cfg(feature = "admin-teardown")]
        {
            require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin)?;
            let event = ctx.accounts.close_registry_fee_vault()?;
            emit_cpi!(event, &mut EventCpiBytes::new());
            Ok(())
        }
    }

    #[discrim = 21]
    pub fn close_registry(ctx: &mut Context<CloseRegistry>) -> Result<()> {
        #[cfg(not(feature = "admin-teardown"))]
        {
            let _ = &ctx;
            Err(DropsetError::TeardownDisabled.into())
        }
        #[cfg(feature = "admin-teardown")]
        {
            require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin)?;
            ctx.accounts.close_registry()
        }
    }

    // ── Post-create admin retuning levers ────────────────────────────
    // Always-on admin mutators (not teardown-gated) that retune values
    // stamped once at create time — a vault's `min_leader_share` floor, a
    // market's create-vault `fee_config` and `taker_fee_ppm`, and the
    // registry-wide defaults future markets inherit. Appended after the
    // teardown surface so discriminants 0–21 keep their numbers: clients
    // key instructions on the discriminant, so inserting mid-list would
    // break every existing client. See the architecture spec,
    // § SetMinLeaderShare, § SetMarketFeeConfig, § SetTakerFee,
    // § SetRegistryDefaults, and § SetDefaultFeeConfig.

    #[discrim = 22]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn set_min_leader_share(
        ctx: &mut Context<SetMinLeaderShare>,
        vault_idx: u32,
        expected_seq: u64,
        min_leader_share: u32,
    ) -> Result<()> {
        let event = ctx
            .accounts
            .set_min_leader_share(vault_idx, expected_seq, min_leader_share)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 23]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn set_market_fee_config(ctx: &mut Context<SetMarketFeeConfig>, atoms: u64) -> Result<()> {
        let event = ctx.accounts.set_market_fee_config(atoms)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 24]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn set_taker_fee(ctx: &mut Context<SetTakerFee>, taker_fee: u16) -> Result<()> {
        let event = ctx.accounts.set_taker_fee(taker_fee)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 25]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn set_registry_defaults(
        ctx: &mut Context<SetRegistryDefaults>,
        taker_fee: Option<u16>,
        max_platform_fee: Option<u16>,
        min_leader_share: Option<u32>,
    ) -> Result<()> {
        let event =
            ctx.accounts
                .set_registry_defaults(taker_fee, max_platform_fee, min_leader_share)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 26]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn set_default_fee_config(
        ctx: &mut Context<SetDefaultFeeConfig>,
        atoms: u64,
    ) -> Result<()> {
        let event = ctx.accounts.set_default_fee_config(atoms)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    // ── Post-create leader levers ────────────────────────────────────
    // Leader-only (not admin) post-open mutators. The leader gate is a
    // single `vault.leader == signer` compare inside the handler rather
    // than an `#[access_control]` attribute — the registry admin set
    // isn't consulted, so there is no shared precondition to hoist (cf.
    // `set_allow_outside_depositors`, discrim 12). Appended after the
    // admin levers so discriminants 0–26 keep their numbers: clients key
    // instructions on the discriminant, so inserting mid-list would break
    // every existing client. See the architecture spec, § SetQuoteAuthority.

    #[discrim = 27]
    pub fn set_quote_authority(
        ctx: &mut Context<SetQuoteAuthority>,
        vault_idx: u32,
        new_authority: Address,
    ) -> Result<()> {
        let event = ctx.accounts.set_quote_authority(vault_idx, new_authority)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    // ── Treasury residual sweep ──────────────────────────────────────
    // Admin-only, always on (not teardown-gated: an unsolicited transfer
    // into a treasury can strand atoms on a live market, and the sweep is
    // also the on-chain read-out of the custody invariant). Appended after
    // the leader levers so discriminants 0–27 keep their numbers. See the
    // architecture spec, § Fee model → Residual sweep.

    #[discrim = 28]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn sweep_residual(ctx: &mut Context<SweepResidual>) -> Result<()> {
        let event = ctx.accounts.sweep_residual()?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    // Appended at the tail for the same reason as `set_quote_authority`
    // above: discriminants 0–28 keep their numbers so no existing client
    // breaks. Belongs with the `set_taker_fee` / `set_min_leader_share`
    // retuning family (`instructions/retune.rs`) by subject, not by
    // discriminant — 28 went to `sweep_residual` above, so this takes 29.
    #[discrim = 29]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn set_max_platform_fee(
        ctx: &mut Context<SetMaxPlatformFee>,
        max_platform_fee: u16,
    ) -> Result<()> {
        let event = ctx.accounts.set_max_platform_fee(max_platform_fee)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    // Leader-only custody rotation, co-signed by the incoming key. A
    // post-create leader lever like `set_quote_authority` (27) by subject,
    // appended at the tail so discriminants 0–29 keep their numbers. See
    // the architecture spec, § SetLeader.
    #[discrim = 30]
    pub fn set_leader(ctx: &mut Context<SetLeader>, vault_idx: u32) -> Result<()> {
        let event = ctx.accounts.set_leader(vault_idx)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    // The vault-name pair, appended at the tail so discriminants 0–30 keep
    // their numbers: the leader's rename, then the admin override (the
    // `freeze_vault` account shape). See the architecture spec,
    // § SetVaultName and § OverrideVaultName.
    #[discrim = 31]
    pub fn set_vault_name(
        ctx: &mut Context<SetVaultName>,
        vault_idx: u32,
        name: String,
    ) -> Result<()> {
        let event = ctx.accounts.set_vault_name(vault_idx, name)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    #[discrim = 32]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn override_vault_name(
        ctx: &mut Context<OverrideVaultName>,
        vault_idx: u32,
        expected_seq: u64,
        name: String,
        lock: bool,
    ) -> Result<()> {
        let event = ctx
            .accounts
            .override_vault_name(vault_idx, expected_seq, name, lock)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    // Leader-only performance-fee retune, a post-create leader lever like
    // `set_quote_authority` (27) by subject, appended at the tail so
    // discriminants 0–32 keep their numbers. Realizes at the old rate
    // before the write, so its `RealizeEvent` (if any) goes out first.
    // See the architecture spec, § SetPerfFeeRate.
    #[discrim = 33]
    pub fn set_perf_fee_rate(
        ctx: &mut Context<SetPerfFeeRate>,
        vault_idx: u32,
        rate_ppm: u32,
    ) -> Result<()> {
        let (realize_event, event) = ctx.accounts.set_perf_fee_rate(vault_idx, rate_ppm)?;
        if let Some(re) = realize_event {
            emit_cpi!(re, &mut EventCpiBytes::new());
        }
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }

    // The router-facing take: `swap`'s matching walk with no `min_out` and
    // no platform fee, erroring unless the whole `amount_in` is consumed.
    // Appended at the tail so discriminants 0–33 keep their numbers. See
    // the architecture spec, § SwapExactIn.
    #[discrim = 34]
    pub fn swap_exact_in(
        ctx: &mut Context<SwapExactIn>,
        side: u8,
        amount_in: u64,
        limit_price_bits: u32,
    ) -> Result<()> {
        let filled = ctx
            .accounts
            .swap_exact_in(side, amount_in, limit_price_bits)?;
        // One `FillEvent` per filled leg, built and emitted one at a time,
        // as `swap` does.
        for leg in &filled {
            let ev = ctx.accounts.fill_event(leg, side)?;
            emit_cpi!(ev);
        }
        Ok(())
    }

    // The registry's per-market vault cap, an admin lever beside
    // `set_registry_defaults` (25) by subject, appended at the tail so
    // discriminants 0–34 keep their numbers. See the architecture spec,
    // § SetMaxVaultsPerMarket.
    #[discrim = 35]
    #[access_control(require_registry_admin(&ctx.accounts.registry, &ctx.accounts.admin))]
    pub fn set_max_vaults_per_market(
        ctx: &mut Context<SetMaxVaultsPerMarket>,
        max_vaults_per_market: u8,
    ) -> Result<()> {
        let event = ctx
            .accounts
            .set_max_vaults_per_market(max_vaults_per_market)?;
        emit_cpi!(event, &mut EventCpiBytes::new());
        Ok(())
    }
}

// Under `asm-entrypoint` the crate's `no-entrypoint` feature stops the
// `#[program]` macro from emitting Anchor's entrypoint — and with it the
// default allocator and panic handler. The assembly provides the
// entrypoint; reinstate the other two so the Rust handlers reached via
// `__anchor_dispatch` still have a heap and a panic path.
#[cfg(all(target_os = "solana", feature = "asm-entrypoint"))]
anchor_lang::pinocchio::default_allocator!();
#[cfg(all(target_os = "solana", feature = "asm-entrypoint"))]
anchor_lang::pinocchio::default_panic_handler!();
