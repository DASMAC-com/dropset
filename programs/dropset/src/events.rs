//! Structured events emitted on cold paths (open / deposit / withdraw /
//! realize) and on the taker hot path (`FillEvent`, per-leg).
//!
//! Per the architecture spec's **Events and emission**, the cold-path
//! events use the default `#[event]` (wincode / borsh-compatible) so
//! they can carry variable-shape data; `FillEvent` uses
//! `#[event(bytemuck)]` because it is fixed-size by construction and
//! lives on the hot path where the zero serializer cost matters.
//!
//! Every event that names a sector by `sector_idx` also carries
//! `vault_seq`, the occupying vault's `Vault::seq`. A sector is reused
//! once its vault drains and is reclaimed, so `sector_idx` alone does not
//! identify a vault across time: an indexer that misses one
//! `CreateVaultEvent` would otherwise attribute the new occupant's fills
//! to the previous one. `(market, sector_idx, vault_seq)` is the stable
//! vault identity.
//!
//! Every event that writes `Vault::name` carries the name as text, padding
//! stripped, with the empty string meaning unset.
//!
//! Every address field is spelled `anchor_lang::Address`, never a bare
//! `Address`, on purpose. The `#[event]` derive sizes an event's stack
//! buffer for `emit_cpi!`'s one-argument form only when it can bound every
//! field, and it recognizes an address only by that path: a bare `Address`
//! leaves its event unbounded, and its one-argument emit fails to compile.
//! Only the events carrying a `String` stay unbounded; they take
//! [`EventCpiBytes`].

use anchor_lang::prelude::*;

use crate::state::RealizeOutcome;
use crate::Price;

/// Capacity of [`EventCpiBytes`]: the self-CPI tag, the discriminator and
/// the largest event that takes it, `CreateVaultEvent` or
/// `OverrideVaultNameEvent` with every name at `VAULT_NAME_LEN`, fit with
/// room to spare (the `the_largest_events_fit_the_cpi_buffer` test pins
/// both).
pub const EVENT_CPI_BYTES: usize = 256;

/// The stack storage an event carrying a `String` is written into for
/// `emit_cpi!`'s second argument: a `String` gives the `#[event]` derive no
/// static bound, so it cannot size a buffer of its own. Every other event
/// takes the one-argument form, whose stack buffer the event type sizes
/// exactly, and which measured cheaper.
pub type EventCpiBytes = anchor_lang::FixedVec<u8, EVENT_CPI_BYTES>;

/// Emitted by `create_vault`.
#[event]
pub struct CreateVaultEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub leader: anchor_lang::Address,
    pub quote_authority: anchor_lang::Address,
    pub perf_fee_rate: u32,
    pub min_leader_share: u32,
    pub allow_outside_depositors: bool,
    /// The name stamped at creation; empty when unset.
    pub name: String,
}

/// Emitted by `close_vault` when a leader moves their vault from the
/// active DLL to the tombstone DLL. Matching stops; depositor flows
/// stay open until the vault drains. A never-seeded vault is reclaimed
/// to the free DLL instead. See the spec's **CloseVault**.
#[event]
pub struct CloseVaultEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub leader: anchor_lang::Address,
    /// Active-DLL length after the move.
    pub active_count_after: u32,
    /// The name the close blanked (and unlocked); empty when it was unset.
    pub name: String,
}

/// Emitted by `freeze_vault` when an admin freezes a vault. The vault
/// stays on the active DLL but `swap` skips it entirely from the next
/// instruction on, so no further fills accrue; quote writes still land
/// but are inert. See the spec's **FreezeVault**.
#[event]
pub struct FreezeVaultEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub leader: anchor_lang::Address,
    /// The name the freeze blanked (and locked); empty when it was unset.
    pub name: String,
}

/// Emitted by `set_vault_name` when a leader renames their vault. A
/// rename to the incumbent emits `old_name == new_name`; treat that as a
/// no-op. See the spec's **SetVaultName**.
#[event]
pub struct SetVaultNameEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub leader: anchor_lang::Address,
    pub old_name: String,
    pub new_name: String,
}

/// Emitted by `override_vault_name` when an admin rewrites a vault's name
/// (blank allowed) and sets or clears its lock. See the spec's
/// **OverrideVaultName**.
#[event]
pub struct OverrideVaultNameEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub admin: anchor_lang::Address,
    /// The lock state written: `true` refuses the leader's `set_vault_name`.
    pub lock: bool,
    pub old_name: String,
    pub new_name: String,
}

/// Emitted by `set_leader` when a leader hands custody of their vault to
/// a new key. Carries the unchanged `quote_authority` so an indexer sees
/// the full post-rotation authority pair without a second read: the
/// rotation deliberately leaves the quoting delegate where it was. See
/// the spec's **SetLeader**.
#[event]
pub struct SetLeaderEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub old_leader: anchor_lang::Address,
    pub new_leader: anchor_lang::Address,
    pub quote_authority: anchor_lang::Address,
}

/// Emitted by `set_quote_authority` when a leader rotates a vault's quoting
/// delegate. An end-of-slot account diff coalesces a rotate-and-rotate-back
/// within one slot into nothing, so this record — not the diff — is how
/// the maker learns its delegation moved. Carries `leader` so an indexer
/// sees the full post-rotation authority pair, mirroring
/// `SetLeaderEvent`. Re-stamping the incumbent is rejected, so every
/// event emitted since that rejection landed has
/// `old_authority != new_authority`; an older one may carry an equal
/// pair, which records no change. See the spec's
/// **SetQuoteAuthority**.
#[event]
pub struct SetQuoteAuthorityEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub leader: anchor_lang::Address,
    pub old_authority: anchor_lang::Address,
    pub new_authority: anchor_lang::Address,
}

/// Emitted by `set_perf_fee_rate` when a leader retunes a vault's
/// performance fee. The handler realizes at `old_rate` first, so any
/// `RealizeEvent` in the same instruction precedes this record and was
/// minted at the old rate. Re-stamping the incumbent rate is rejected,
/// so `old_rate != new_rate`. See the spec's **SetPerfFeeRate**.
#[event]
pub struct SetPerfFeeRateEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub leader: anchor_lang::Address,
    /// Rate in ppm before the change.
    pub old_rate: u32,
    /// Rate in ppm after the change.
    pub new_rate: u32,
}

/// Emitted by `set_min_leader_share` when an admin retunes a vault's
/// skin-in-the-game floor after creation. See the spec's
/// **SetMinLeaderShare**.
#[event]
pub struct SetMinLeaderShareEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub min_leader_share: u32,
}

/// Emitted by `set_market_fee_config` when an admin retunes a market's
/// per-`CreateVault` fee. Load-bearing for teardown: the chain does not
/// enumerate the set of historical fee mints, so the admin reconstructs
/// it off-chain from these events to sweep every fee ATA. See the spec's
/// **SetMarketFeeConfig** and **Account lifecycle and rent reclamation**.
#[event]
pub struct SetMarketFeeConfigEvent {
    pub market: anchor_lang::Address,
    pub mint: anchor_lang::Address,
    pub token_program: anchor_lang::Address,
    pub atoms: u64,
}

/// Emitted by `set_default_fee_config` when an admin retunes the
/// registry's `default_fee_config` — the create-vault fee future markets
/// inherit at `create_market`. Load-bearing for teardown for the same
/// reason as [`SetMarketFeeConfigEvent`]: this lever creates a fresh
/// registry fee ATA for the new mint, so the off-chain historical-fee-mint
/// set the admin sweeps at teardown is reconstructed from these events
/// alongside `SetMarketFeeConfig`'s. See the spec's **SetDefaultFeeConfig**
/// and **Account lifecycle and rent reclamation**.
#[event]
pub struct SetDefaultFeeConfigEvent {
    pub mint: anchor_lang::Address,
    pub token_program: anchor_lang::Address,
    pub atoms: u64,
}

/// Emitted by `set_taker_fee` when an admin retunes a market's taker
/// fee (ppm, [`crate::Ppm16`]) after creation. The fee is read on the
/// swap hot path; this is the only lever that moves it post-`create_market`.
/// See the spec's **SetTakerFee**.
#[event]
pub struct SetTakerFeeEvent {
    pub market: anchor_lang::Address,
    pub taker_fee: u16,
}

/// Emitted by `sweep_residual` on every call — including the `swept == 0`
/// case, so the instruction doubles as an on-chain read-out of the
/// treasury custody invariant's three terms. A non-zero `swept` is the
/// expected case: atoms nobody claims, from an exact-in fill residue or a
/// recovered unsolicited transfer. A `treasury_amount` *below*
/// `vault_sum + accrued_fee` is the one unhealthy reading, where nothing
/// is swept and the treasury cannot cover its claims. The inbound legs
/// reject a short delivery, so it marks an issuer lever acting on the
/// treasury — a Token-2022 permanent delegate moving its atoms. See the
/// spec's **Fee model → Residual sweep**.
#[event]
pub struct SweepResidualEvent {
    pub market: anchor_lang::Address,
    /// Leg swept — one of the market's two mints.
    pub mint: anchor_lang::Address,
    /// Token account the residual was paid to. Recorded because it is the
    /// one account the caller chooses freely — every other account on the
    /// instruction is pinned by a constraint — so it is the one term of
    /// the read-out an account diff can't attribute on its own.
    ///
    /// Named to match the two close-payout instructions, which pay out to
    /// a `token_recipient` of exactly this kind.
    pub token_recipient: anchor_lang::Address,
    /// `treasury.amount` read before the transfer.
    pub treasury_amount: u64,
    /// `Σ vault.<leg>_atoms` over every sector in the slab.
    pub vault_sum: u64,
    /// The leg's accrued counter — subtracted, never touched.
    pub accrued_fee: u64,
    /// Atoms transferred out: `treasury_amount − vault_sum − accrued_fee`,
    /// saturating at zero.
    pub swept: u64,
}

/// Emitted by `close_market_treasury` as a market treasury leg is drained
/// and destroyed during teardown.
///
/// The close is the **only** path that moves a leg's accrued taker fee out
/// of custody — `sweep_residual` subtracts the accrued counters by design
/// and no other harvest instruction exists. Without this record an indexer
/// reconciling fee revenue would see `accrued_<leg>_fee_atoms` read zero on
/// its next poll and then the treasury account disappear, with no on-chain
/// statement of where the atoms went. `drained` and `accrued_fee` together
/// split the outbound transfer into the protocol's revenue and everything
/// else (unsolicited transfers, dust), so the payout reconciles without
/// reading state that no longer exists.
#[event]
pub struct CloseMarketTreasuryEvent {
    pub market: anchor_lang::Address,
    /// Leg closed — one of the market's two mints.
    pub mint: anchor_lang::Address,
    /// `true` when `mint` is the market's base leg. Carried explicitly
    /// because the market account is closed moments later, so a consumer
    /// cannot re-derive the leg from chain state afterwards.
    pub is_base: bool,
    /// Token account the drain was aimed at. What it *received* is
    /// `drained` less any transfer fee the mint withheld in transit, so on
    /// a Token-2022 transfer-fee mint the credit is smaller than the debit
    /// recorded below.
    pub token_recipient: anchor_lang::Address,
    /// Address the treasury's rent lamports were paid to.
    pub rent_recipient: anchor_lang::Address,
    /// `treasury.amount` read immediately before the drain — every atom
    /// that left, protocol revenue and residual alike.
    pub drained: u64,
    /// The leg's `accrued_<leg>_fee_atoms` at close, zeroed by this
    /// instruction: the protocol-revenue share of `drained`. The rest,
    /// `drained.saturating_sub(accrued_fee)`, is residual that no counter
    /// claimed — normally an unsolicited transfer that arrived after the
    /// last sweep, or a balance adopted with a squatted ATA at market
    /// birth.
    ///
    /// **Saturate that subtraction.** `accrued_fee` can exceed `drained`
    /// when an issuer lever (a Token-2022 permanent delegate) has moved
    /// treasury atoms the counter still claims — the same shortfall
    /// `sweep_residual` saturates against. Both terms are reported raw so
    /// the shortfall stays visible; it is the consumer that must not
    /// underflow.
    pub accrued_fee: u64,
}

/// Emitted by `close_registry_fee_vault` as a registry fee ATA is drained
/// and destroyed during teardown.
///
/// The registry-side counterpart to [`CloseMarketTreasuryEvent`], and
/// outbound for the same reason: nothing else moves tokens out of a fee
/// ATA, so this close is where collected `create_market` / `create_vault`
/// fee revenue leaves custody. A registry may hold one such ATA per
/// historical fee mint, each closed by its own call, so `fee_mint` is what
/// distinguishes the records.
#[event]
pub struct CloseRegistryFeeVaultEvent {
    /// Mint of the fee vault closed — the discriminator across a
    /// registry's several historical fee ATAs.
    pub fee_mint: anchor_lang::Address,
    /// Token account the drain was aimed at. As on the market-treasury
    /// event, what it received is `collected` less any transfer fee the
    /// mint withheld in transit.
    pub token_recipient: anchor_lang::Address,
    /// Address the fee vault's rent lamports were paid to.
    pub rent_recipient: anchor_lang::Address,
    /// `fee_vault.amount` read immediately before the drain: the fees this
    /// vault accumulated over its life, plus anything sent to it
    /// unsolicited. The registry tracks no per-mint counter to split those
    /// two apart, so unlike the market-treasury event there is no accrued
    /// term to carry.
    pub collected: u64,
}

/// Emitted by `set_max_platform_fee` when an admin retunes a market's
/// ceiling (bps, [`crate::Bps16`]) on the caller-declared platform fee.
/// Read on the swap hot path to reject an over-cap declaration. The
/// ceiling is what bounds a permissionless integrator's cut of a taker's
/// output, so a move here is the one governance action that changes how
/// much any router may skim — worth an indexable record of its own.
#[event]
pub struct SetMaxPlatformFeeEvent {
    pub market: anchor_lang::Address,
    pub max_platform_fee: u16,
}

/// Emitted by `set_registry_defaults` when an admin retunes the
/// registry-wide defaults stamped onto *future* markets. Carries the
/// resulting values of every default the instruction can touch — not
/// just the fields changed on this call — so an indexer sees the full
/// post-update default set regardless of which `Option`s were supplied.
/// Existing markets are unaffected. See the spec's **SetRegistryDefaults**.
#[event]
pub struct SetRegistryDefaultsEvent {
    pub default_taker_fee: u16,
    pub default_max_platform_fee: u16,
    pub default_min_leader_share: u32,
}

/// Emitted by `set_max_vaults_per_market` when an admin retunes the
/// registry's per-market vault cap. The cap is read live by every
/// `create_vault`, so the move applies to every market at once. Lowering it
/// below a market's active count closes no vault: that market's
/// `create_vault` refuses until the count falls below the cap. See the
/// spec's **SetMaxVaultsPerMarket**.
#[event]
pub struct SetMaxVaultsPerMarketEvent {
    /// The cap before this call.
    pub old_max_vaults_per_market: u8,
    /// The cap after this call.
    pub max_vaults_per_market: u8,
}

/// Emitted by `deposit` after share accounting + basis math.
#[event]
pub struct DepositEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub depositor: anchor_lang::Address,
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

/// Emitted by `withdraw` after share burn + basis crystallization.
#[event]
pub struct WithdrawEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub depositor: anchor_lang::Address,
    pub is_leader: bool,
    pub shares_in: u64,
    pub base_out: u64,
    pub quote_out: u64,
    pub total_shares_after: u64,
    pub leader_shares_after: u64,
    pub base_atoms_after: u64,
    pub quote_atoms_after: u64,
    /// Signed PnL delta crystallized on this withdrawal (outside path).
    pub realized_pnl_delta: i64,
}

/// Emitted by `deposit` / `withdraw` (and `set_perf_fee_rate`, which
/// realizes at the old rate first) whenever the implicit `Realize` step
/// mints new shares to the leader. Per spec, the hot path never
/// touches `Realize`, so swap does not emit this.
#[event]
pub struct RealizeEvent {
    pub market: anchor_lang::Address,
    pub sector_idx: u32,
    /// The occupying vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: u64,
    pub shares_minted: u64,
    pub leader_shares_after: u64,
    pub total_shares_after: u64,
    pub hwm_after: u64,
}

impl RealizeEvent {
    /// Build the conditional `RealizeEvent` shared by every deposit /
    /// withdraw handler. The implicit `Realize` step only mints shares
    /// when `VPS` clears the high-water mark, so each handler emits
    /// `Some` solely on that case and `None` otherwise. `shares_minted`
    /// and `hwm_after` come off the `realize_in_place` outcome; the
    /// caller supplies its post-state `leader_shares_after` /
    /// `total_shares_after` (the local share totals differ per handler).
    pub fn from_outcome(
        outcome: &RealizeOutcome,
        market: Address,
        sector_idx: u32,
        vault_seq: u64,
        leader_shares_after: u64,
        total_shares_after: u64,
    ) -> Option<Self> {
        (outcome.shares_minted > 0).then_some(RealizeEvent {
            market,
            sector_idx,
            vault_seq,
            shares_minted: outcome.shares_minted,
            leader_shares_after,
            total_shares_after,
            hwm_after: outcome.hwm_after,
        })
    }
}

/// Per-leg fill record. Bytemuck-serialized via `emit_cpi!` so the
/// inner-instruction data carries the canonical trade record at
/// `~1000 CU` + payload size per emit — the hot path can afford it.
///
/// Spec § **Events and emission → Granularity**: every leg is recorded,
/// no truncation. A sweep that exceeds one self-CPI's instruction-data
/// budget splits across multiple `emit_cpi!` calls.
///
/// Every field but the two `Price`s (native `u32`s at 4-aligned offsets)
/// is an alignment-1 Pod wrapper, so the body is padding-free; the IDL
/// still renders the wrappers as integers.
#[event(bytemuck)]
pub struct FillEvent {
    pub market: anchor_lang::Address,
    pub taker: anchor_lang::Address,
    pub leader: anchor_lang::Address,
    pub quote_authority: anchor_lang::Address,
    pub sector_idx: PodU32,
    pub level_idx: PodU32,
    /// The filled vault's `Vault::seq`. `(market, sector_idx, vault_seq)`
    /// identifies a vault across sector reuse; `sector_idx` alone does not.
    pub vault_seq: PodU64,
    pub fill_price: Price,
    /// The level's `Position::flip_price` at emit, or zero when the level
    /// cannot flip (its flip price is not matchable). On a primary leg it
    /// is where the proceeds now rest, so the spread the level will
    /// capture is `flip_price` against `fill_price` on the event alone.
    /// On a flipped leg it equals `fill_price`: the leg filled at it.
    pub flip_price: Price,
    pub fill_base: PodU64,
    pub fill_quote: PodU64,
    /// The allowance left, after this leg, on the side it consumed, in
    /// that side's atoms: `Position::size` for a primary leg,
    /// `Position::flip_size` for a flipped one (see `leg_kind`).
    pub remaining_after: PodU64,
    pub base_atoms_after: PodU64,
    pub quote_atoms_after: PodU64,
    pub nonce_after: PodU64,
    pub taker_fee_atoms: PodU64,
    /// The taker's direction: `0` for a Buy, `1` for a Sell. It does not
    /// name the array filled — a Buy fills either `asks[level_idx].size`
    /// or the flipped `bids[level_idx].flip_size`, and a Sell the mirror;
    /// `leg_kind` says which.
    pub side: u8,
    /// `LEG_KIND_PRIMARY` (`0`) when the leg consumed the ladder's own
    /// side (`Position::size`), `LEG_KIND_FLIPPED` (`1`) when it consumed
    /// the flipped side (`Position::flip_size`).
    pub leg_kind: u8,
    /// Reserve for later fields. A carve takes bytes from the front, moves
    /// no other field, and reads all-zero as the pre-carve meaning — every
    /// emit writes it zero; see the architecture spec's **Events and
    /// emission**.
    pub _reserved: [u8; 46],
}

/// [`FillEvent::leg_kind`] for a leg that consumed `Position::size`.
pub const LEG_KIND_PRIMARY: u8 = 0;
/// [`FillEvent::leg_kind`] for a leg that consumed `Position::flip_size`.
pub const LEG_KIND_FLIPPED: u8 = 1;

// Pin the bytemuck wire layout: off-chain decoders read this body
// verbatim, so a size or offset change must be a deliberate edit here.
const _: () = assert!(core::mem::size_of::<FillEvent>() == 256);
const _: () = assert!(core::mem::offset_of!(FillEvent, vault_seq) == 136);
const _: () = assert!(core::mem::offset_of!(FillEvent, fill_price) == 144);
const _: () = assert!(core::mem::offset_of!(FillEvent, side) == 208);
const _: () = assert!(core::mem::offset_of!(FillEvent, _reserved) == 210);

/// Emitted once per `swap` that skimmed a caller-declared platform fee —
/// never on the no-integrator path, and never when the declared rate
/// rounds the fee down to zero atoms.
///
/// Deliberately **not** folded into [`FillEvent`]: the platform fee is
/// computed once on the aggregate output after the taker fee, not per
/// `(vault, level)` leg, so putting it on a per-leg record would either
/// duplicate one number across every leg or arbitrarily attribute it to
/// one of them. A multi-leg swap emits N `FillEvent`s and at most one of
/// these.
///
/// This is the integrator's only on-chain receipt. The fee is paid out
/// immediately and accrues no state (per the design: zero new state, no
/// claim instruction), so without this event there is nothing for an
/// integrator to reconcile revenue against short of re-deriving the
/// transfer from raw inner instructions.
#[event]
pub struct PlatformFeeEvent {
    pub market: anchor_lang::Address,
    pub taker: anchor_lang::Address,
    /// Owner of the destination token account — the integrator being paid.
    pub fee_authority: anchor_lang::Address,
    /// Mint the fee was paid in: the swap's **output** leg (base on a Buy,
    /// quote on a Sell), so a consumer needn't re-derive it from `side`.
    pub mint: anchor_lang::Address,
    /// Atoms transferred, after the taker fee and rounded down.
    pub atoms: u64,
    /// The rate the caller declared, in bps — recorded alongside `atoms`
    /// so the rounding is auditable from the event alone.
    pub platform_fee_bps: u16,
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::VAULT_NAME_LEN;

    /// Write `event` behind the self-CPI tag, as `emit_cpi!`'s storage form
    /// does, and return the bytes it took.
    fn emitted_len(event: &impl anchor_lang::Event) -> usize {
        let mut bytes = EventCpiBytes::new();
        bytes
            .try_extend_from_slice(anchor_lang::event::EVENT_IX_TAG_LE)
            .expect("the tag fits");
        anchor_lang::Event::try_write_data(event, &mut bytes).expect("the event fits");
        bytes.len()
    }

    /// The two largest events that take [`EventCpiBytes`], every name at
    /// `VAULT_NAME_LEN`, fit it: `CreateVaultEvent` carries the most fixed
    /// bytes and one name, `OverrideVaultNameEvent` two names. A longer
    /// event would fail the emit at run time.
    #[test]
    fn the_largest_events_fit_the_cpi_buffer() {
        let name = "n".repeat(VAULT_NAME_LEN);
        let create = CreateVaultEvent {
            market: Address::default(),
            sector_idx: u32::MAX,
            vault_seq: u64::MAX,
            leader: Address::default(),
            quote_authority: Address::default(),
            perf_fee_rate: u32::MAX,
            min_leader_share: u32::MAX,
            allow_outside_depositors: true,
            name: name.clone(),
        };
        let rename = OverrideVaultNameEvent {
            market: Address::default(),
            sector_idx: u32::MAX,
            vault_seq: u64::MAX,
            admin: Address::default(),
            lock: true,
            old_name: name.clone(),
            new_name: name,
        };
        for len in [emitted_len(&create), emitted_len(&rename)] {
            assert!(len <= EVENT_CPI_BYTES, "{len} bytes past the buffer");
        }
    }
}
