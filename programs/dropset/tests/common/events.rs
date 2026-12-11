//! Decoders for the structured events the program emits via
//! `emit_cpi!`.
//!
//! anchor v2's `emit_cpi!` records each event as a self-CPI to the
//! program (authority = the `__event_authority` PDA), so the event data
//! lands in the transaction's *inner* instructions rather than the logs.
//! Each such inner-instruction `data` is
//!
//! ```text
//! EVENT_IX_TAG_LE (8)  ++  DISCRIMINATOR (8)  ++  body
//! ```
//!
//! where the body is the borsh wire form (wincode `BORSH_CONFIG`) for a
//! plain `#[event]` and the raw `repr(C)` bytes for `#[event(bytemuck)]`
//! (`FillEvent`). These helpers pull the tag-stripped payloads off a
//! [`TransactionMetadata`] and decode the fields under assertion. The
//! field order / encoding mirrors `events.rs` and the borsh wire format
//! (little-endian primitives, 1-byte `bool`, 32-byte `Address`) — so
//! these decoders double as a pin on that wire format.

#![allow(dead_code)]

use anchor_lang::{bytemuck, event::EVENT_IX_TAG_LE, Discriminator};
use dropset::{
    CloseMarketTreasuryEvent, CloseRegistryFeeVaultEvent, CloseVaultEvent, CreateVaultEvent,
    DepositEvent, FillEvent, FreezeVaultEvent, OverrideVaultNameEvent, PlatformFeeEvent,
    RealizeEvent, SetDefaultFeeConfigEvent, SetLeaderEvent, SetMarketFeeConfigEvent,
    SetMaxPlatformFeeEvent, SetMaxVaultsPerMarketEvent, SetMinLeaderShareEvent,
    SetPerfFeeRateEvent, SetQuoteAuthorityEvent, SetRegistryDefaultsEvent, SetTakerFeeEvent,
    SetVaultNameEvent, SweepResidualEvent, WithdrawEvent,
};
use litesvm::types::TransactionMetadata;

/// Every event-CPI payload (`[disc(8)][body]`, tag stripped) emitted by
/// the transaction, in emission order.
pub fn event_payloads(meta: &TransactionMetadata) -> Vec<Vec<u8>> {
    meta.inner_instructions
        .iter()
        .flatten()
        .map(|ii| ii.instruction.data.as_slice())
        .filter(|data| data.starts_with(EVENT_IX_TAG_LE))
        .map(|data| data[EVENT_IX_TAG_LE.len()..].to_vec())
        .collect()
}

/// Tag-stripped bodies (discriminator stripped too) of every emitted
/// event whose discriminator matches `T`.
fn bodies_of<T: Discriminator>(meta: &TransactionMetadata) -> Vec<Vec<u8>> {
    let disc = T::DISCRIMINATOR;
    event_payloads(meta)
        .into_iter()
        .filter(|p| p.starts_with(disc))
        .map(|p| p[disc.len()..].to_vec())
        .collect()
}

/// The single emitted event of type `T`, or a panic if there isn't
/// exactly one.
fn one_body<T: Discriminator>(meta: &TransactionMetadata) -> Vec<u8> {
    let mut bodies = bodies_of::<T>(meta);
    assert_eq!(
        bodies.len(),
        1,
        "expected exactly one {} event, found {}",
        core::any::type_name::<T>(),
        bodies.len()
    );
    bodies.pop().unwrap()
}

/// How many events of type `T` the transaction emitted.
pub fn count<T: Discriminator>(meta: &TransactionMetadata) -> usize {
    bodies_of::<T>(meta).len()
}

// ── borsh cursor ───────────────────────────────────────────────────────

struct Cursor<'a> {
    buf: &'a [u8],
    pos: usize,
}

impl<'a> Cursor<'a> {
    fn new(buf: &'a [u8]) -> Self {
        Self { buf, pos: 0 }
    }
    fn take(&mut self, n: usize) -> &'a [u8] {
        let s = &self.buf[self.pos..self.pos + n];
        self.pos += n;
        s
    }
    fn pubkey(&mut self) -> [u8; 32] {
        self.take(32).try_into().unwrap()
    }
    fn u16(&mut self) -> u16 {
        u16::from_le_bytes(self.take(2).try_into().unwrap())
    }
    fn u32(&mut self) -> u32 {
        u32::from_le_bytes(self.take(4).try_into().unwrap())
    }
    fn u64(&mut self) -> u64 {
        u64::from_le_bytes(self.take(8).try_into().unwrap())
    }
    fn i64(&mut self) -> i64 {
        i64::from_le_bytes(self.take(8).try_into().unwrap())
    }
    fn u8(&mut self) -> u8 {
        self.take(1)[0]
    }
    fn bool(&mut self) -> bool {
        self.take(1)[0] != 0
    }
    /// Borsh `String`: a `u32` byte length, then the UTF-8 bytes.
    fn string(&mut self) -> String {
        let len = self.u32() as usize;
        String::from_utf8(self.take(len).to_vec()).unwrap()
    }
    /// Assert the whole body was consumed — catches a wire-format drift
    /// (an added / reordered / wrong-width field) that a field-by-field
    /// read would otherwise mask.
    fn finish(self) {
        assert_eq!(self.pos, self.buf.len(), "event body had trailing bytes");
    }
}

// ── decoded shapes ─────────────────────────────────────────────────────
// Addresses are kept as raw bytes so a test compares against
// `pubkey.to_bytes()` without depending on the on-chain `Address` type.

#[derive(Debug)]
pub struct CreateVault {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub leader: [u8; 32],
    pub quote_authority: [u8; 32],
    pub perf_fee_rate: u32,
    pub min_leader_share: u32,
    pub allow_outside_depositors: bool,
    pub name: String,
}

pub fn create_vault(meta: &TransactionMetadata) -> CreateVault {
    let body = one_body::<CreateVaultEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = CreateVault {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        leader: c.pubkey(),
        quote_authority: c.pubkey(),
        perf_fee_rate: c.u32(),
        min_leader_share: c.u32(),
        allow_outside_depositors: c.bool(),
        name: c.string(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct CloseVault {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub leader: [u8; 32],
    pub active_count_after: u32,
    pub name: String,
}

pub fn close_vault(meta: &TransactionMetadata) -> CloseVault {
    let body = one_body::<CloseVaultEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = CloseVault {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        leader: c.pubkey(),
        active_count_after: c.u32(),
        name: c.string(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct FreezeVault {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub leader: [u8; 32],
    pub name: String,
}

pub fn freeze_vault(meta: &TransactionMetadata) -> FreezeVault {
    let body = one_body::<FreezeVaultEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = FreezeVault {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        leader: c.pubkey(),
        name: c.string(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetVaultName {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub leader: [u8; 32],
    pub old_name: String,
    pub new_name: String,
}

pub fn set_vault_name(meta: &TransactionMetadata) -> SetVaultName {
    let body = one_body::<SetVaultNameEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetVaultName {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        leader: c.pubkey(),
        old_name: c.string(),
        new_name: c.string(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct OverrideVaultName {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub admin: [u8; 32],
    pub lock: bool,
    pub old_name: String,
    pub new_name: String,
}

pub fn override_vault_name(meta: &TransactionMetadata) -> OverrideVaultName {
    let body = one_body::<OverrideVaultNameEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = OverrideVaultName {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        admin: c.pubkey(),
        lock: c.bool(),
        old_name: c.string(),
        new_name: c.string(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetLeader {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub old_leader: [u8; 32],
    pub new_leader: [u8; 32],
    pub quote_authority: [u8; 32],
}

pub fn set_leader(meta: &TransactionMetadata) -> SetLeader {
    let body = one_body::<SetLeaderEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetLeader {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        old_leader: c.pubkey(),
        new_leader: c.pubkey(),
        quote_authority: c.pubkey(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetQuoteAuthority {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub leader: [u8; 32],
    pub old_authority: [u8; 32],
    pub new_authority: [u8; 32],
}

pub fn set_quote_authority(meta: &TransactionMetadata) -> SetQuoteAuthority {
    let body = one_body::<SetQuoteAuthorityEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetQuoteAuthority {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        leader: c.pubkey(),
        old_authority: c.pubkey(),
        new_authority: c.pubkey(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetPerfFeeRate {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub leader: [u8; 32],
    pub old_rate: u32,
    pub new_rate: u32,
}

pub fn set_perf_fee_rate(meta: &TransactionMetadata) -> SetPerfFeeRate {
    let body = one_body::<SetPerfFeeRateEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetPerfFeeRate {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        leader: c.pubkey(),
        old_rate: c.u32(),
        new_rate: c.u32(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetMinLeaderShare {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub min_leader_share: u32,
}

pub fn set_min_leader_share(meta: &TransactionMetadata) -> SetMinLeaderShare {
    let body = one_body::<SetMinLeaderShareEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetMinLeaderShare {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        min_leader_share: c.u32(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetMarketFeeConfig {
    pub market: [u8; 32],
    pub mint: [u8; 32],
    pub token_program: [u8; 32],
    pub atoms: u64,
}

pub fn set_market_fee_config(meta: &TransactionMetadata) -> SetMarketFeeConfig {
    let body = one_body::<SetMarketFeeConfigEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetMarketFeeConfig {
        market: c.pubkey(),
        mint: c.pubkey(),
        token_program: c.pubkey(),
        atoms: c.u64(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetTakerFee {
    pub market: [u8; 32],
    pub taker_fee: u16,
}

pub fn set_taker_fee(meta: &TransactionMetadata) -> SetTakerFee {
    let body = one_body::<SetTakerFeeEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetTakerFee {
        market: c.pubkey(),
        taker_fee: c.u16(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SweepResidual {
    pub market: [u8; 32],
    pub mint: [u8; 32],
    pub token_recipient: [u8; 32],
    pub treasury_amount: u64,
    pub vault_sum: u64,
    pub accrued_fee: u64,
    pub swept: u64,
}

pub fn sweep_residual(meta: &TransactionMetadata) -> SweepResidual {
    let body = one_body::<SweepResidualEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SweepResidual {
        market: c.pubkey(),
        mint: c.pubkey(),
        token_recipient: c.pubkey(),
        treasury_amount: c.u64(),
        vault_sum: c.u64(),
        accrued_fee: c.u64(),
        swept: c.u64(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct CloseMarketTreasury {
    pub market: [u8; 32],
    pub mint: [u8; 32],
    pub is_base: bool,
    pub token_recipient: [u8; 32],
    pub rent_recipient: [u8; 32],
    pub drained: u64,
    pub accrued_fee: u64,
}

pub fn close_market_treasury(meta: &TransactionMetadata) -> CloseMarketTreasury {
    let body = one_body::<CloseMarketTreasuryEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = CloseMarketTreasury {
        market: c.pubkey(),
        mint: c.pubkey(),
        is_base: c.bool(),
        token_recipient: c.pubkey(),
        rent_recipient: c.pubkey(),
        drained: c.u64(),
        accrued_fee: c.u64(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct CloseRegistryFeeVault {
    pub fee_mint: [u8; 32],
    pub token_recipient: [u8; 32],
    pub rent_recipient: [u8; 32],
    pub collected: u64,
}

pub fn close_registry_fee_vault(meta: &TransactionMetadata) -> CloseRegistryFeeVault {
    let body = one_body::<CloseRegistryFeeVaultEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = CloseRegistryFeeVault {
        fee_mint: c.pubkey(),
        token_recipient: c.pubkey(),
        rent_recipient: c.pubkey(),
        collected: c.u64(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetDefaultFeeConfig {
    pub mint: [u8; 32],
    pub token_program: [u8; 32],
    pub atoms: u64,
}

pub fn set_default_fee_config(meta: &TransactionMetadata) -> SetDefaultFeeConfig {
    let body = one_body::<SetDefaultFeeConfigEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetDefaultFeeConfig {
        mint: c.pubkey(),
        token_program: c.pubkey(),
        atoms: c.u64(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetMaxPlatformFee {
    pub market: [u8; 32],
    pub max_platform_fee: u16,
}

pub fn set_max_platform_fee(meta: &TransactionMetadata) -> SetMaxPlatformFee {
    let body = one_body::<SetMaxPlatformFeeEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetMaxPlatformFee {
        market: c.pubkey(),
        max_platform_fee: c.u16(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetRegistryDefaults {
    pub default_taker_fee: u16,
    pub default_max_platform_fee: u16,
    pub default_min_leader_share: u32,
}

pub fn set_registry_defaults(meta: &TransactionMetadata) -> SetRegistryDefaults {
    let body = one_body::<SetRegistryDefaultsEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetRegistryDefaults {
        default_taker_fee: c.u16(),
        default_max_platform_fee: c.u16(),
        default_min_leader_share: c.u32(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct SetMaxVaultsPerMarket {
    pub old_max_vaults_per_market: u8,
    pub max_vaults_per_market: u8,
}

pub fn set_max_vaults_per_market(meta: &TransactionMetadata) -> SetMaxVaultsPerMarket {
    let body = one_body::<SetMaxVaultsPerMarketEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = SetMaxVaultsPerMarket {
        old_max_vaults_per_market: c.u8(),
        max_vaults_per_market: c.u8(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct PlatformFee {
    pub market: [u8; 32],
    pub taker: [u8; 32],
    pub fee_authority: [u8; 32],
    pub mint: [u8; 32],
    pub atoms: u64,
    pub platform_fee_bps: u16,
}

/// Decode the single `PlatformFeeEvent` a fee-bearing swap emits. Panics if
/// there isn't exactly one, which is the assertion a caller wants: the
/// no-fee, soft-reverted, and rounds-to-zero paths must emit none at all.
pub fn platform_fee(meta: &TransactionMetadata) -> PlatformFee {
    let body = one_body::<PlatformFeeEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = PlatformFee {
        market: c.pubkey(),
        taker: c.pubkey(),
        fee_authority: c.pubkey(),
        mint: c.pubkey(),
        atoms: c.u64(),
        platform_fee_bps: c.u16(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct Deposit {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub depositor: [u8; 32],
    pub is_leader: bool,
    pub is_seeding: bool,
    pub base_in: u64,
    pub quote_in: u64,
    pub shares_out: u64,
    pub total_shares_after: u64,
    pub leader_shares_after: u64,
    pub base_atoms_after: u64,
    pub quote_atoms_after: u64,
}

pub fn deposit(meta: &TransactionMetadata) -> Deposit {
    let body = one_body::<DepositEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = Deposit {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        depositor: c.pubkey(),
        is_leader: c.bool(),
        is_seeding: c.bool(),
        base_in: c.u64(),
        quote_in: c.u64(),
        shares_out: c.u64(),
        total_shares_after: c.u64(),
        leader_shares_after: c.u64(),
        base_atoms_after: c.u64(),
        quote_atoms_after: c.u64(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct Withdraw {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub depositor: [u8; 32],
    pub is_leader: bool,
    pub shares_in: u64,
    pub base_out: u64,
    pub quote_out: u64,
    pub total_shares_after: u64,
    pub leader_shares_after: u64,
    pub base_atoms_after: u64,
    pub quote_atoms_after: u64,
    pub realized_pnl_delta: i64,
}

pub fn withdraw(meta: &TransactionMetadata) -> Withdraw {
    let body = one_body::<WithdrawEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = Withdraw {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        depositor: c.pubkey(),
        is_leader: c.bool(),
        shares_in: c.u64(),
        base_out: c.u64(),
        quote_out: c.u64(),
        total_shares_after: c.u64(),
        leader_shares_after: c.u64(),
        base_atoms_after: c.u64(),
        quote_atoms_after: c.u64(),
        realized_pnl_delta: c.i64(),
    };
    c.finish();
    d
}

#[derive(Debug)]
pub struct Realize {
    pub market: [u8; 32],
    pub sector_idx: u32,
    pub vault_seq: u64,
    pub shares_minted: u64,
    pub leader_shares_after: u64,
    pub total_shares_after: u64,
    pub hwm_after: u64,
}

pub fn realize(meta: &TransactionMetadata) -> Realize {
    let body = one_body::<RealizeEvent>(meta);
    let mut c = Cursor::new(&body);
    let d = Realize {
        market: c.pubkey(),
        sector_idx: c.u32(),
        vault_seq: c.u64(),
        shares_minted: c.u64(),
        leader_shares_after: c.u64(),
        total_shares_after: c.u64(),
        hwm_after: c.u64(),
    };
    c.finish();
    d
}

/// All `FillEvent`s emitted, in order. `FillEvent` is
/// `#[event(bytemuck)]`, so the body is the raw `repr(C)` struct and
/// decodes straight into the real type. Every decoded body's reserve is
/// asserted all-zero — the carve rule's precondition, as for accounts.
pub fn fills(meta: &TransactionMetadata) -> Vec<FillEvent> {
    bodies_of::<FillEvent>(meta)
        .iter()
        .map(|b| {
            assert_eq!(
                b.len(),
                core::mem::size_of::<FillEvent>(),
                "FillEvent body size mismatch"
            );
            let ev = bytemuck::pod_read_unaligned::<FillEvent>(b);
            assert!(
                ev._reserved.iter().all(|&x| x == 0),
                "FillEvent._reserved is not all-zero"
            );
            ev
        })
        .collect()
}
