//! Bounds-checked access to the [`Vault`] sectors in a [`Market`]'s slab
//! tail. Centralizes the `u32`-index range check so business logic in the
//! instruction handlers stops touching the physical slab layout.

use anchor_lang::{address_eq, prelude::*};

use crate::errors::DropsetError;

use super::{names_collide, Market, Vault, VAULT_NAME_LEN};

/// Typed, bounds-checked access to the [`Vault`] sectors in the slab
/// tail. Centralizes the `u32`-index range check every handler used to
/// open-code as `require!((idx as usize) < len, InvalidSectorIndex)`
/// before indexing `as_slice()` / `as_mut_slice()`, so business logic
/// stops touching the physical slab layout. Both methods are a named
/// borrow over the same `get` / `get_mut` the slice index already
/// performs — zero-cost relative to the previous `[idx]` access, which
/// paid for the identical bounds comparison (it just panicked instead
/// of returning [`DropsetError::InvalidSectorIndex`]).
pub trait VaultAccess {
    /// Borrow sector `sector` immutably, or
    /// [`DropsetError::InvalidSectorIndex`] when it is past the slab
    /// tail.
    fn read_vault(&self, sector: u32) -> Result<&Vault>;

    /// Borrow sector `sector` mutably, or
    /// [`DropsetError::InvalidSectorIndex`] when it is past the slab
    /// tail.
    fn mutate_vault(&mut self, sector: u32) -> Result<&mut Vault>;

    /// Sum one leg's vault inventory across the **whole slab** — the
    /// atoms the treasury holds that some depositor or leader still has a
    /// claim on. `is_base` selects the leg.
    ///
    /// Every sector is counted, not just the active DLL: a tombstoned
    /// vault still holds depositor claims, and a reclaimed (free-list)
    /// sector keeps its atom fields until `allocate_sector` re-zeroes them
    /// on reuse. Counting every sector can only *overstate* the claim,
    /// which errs toward leaving atoms in custody. Cheap enough for the
    /// cold admin paths that use it — O(slab), where only the active set
    /// is capped (at most `MAX_VAULTS_PER_MARKET_BOUND`) and tombstoned /
    /// free sectors add to it.
    ///
    /// Shared by `sweep_residual` (which subtracts it, plus the accrued
    /// fee, to find the unclaimed residual) and `close_market_treasury`
    /// (which requires it zero before draining the rest), so the
    /// whole-slab rule can't drift between the instruction that measures a
    /// claim and the one that acts on its absence. Saturating, and `u128`
    /// so a corrupt slab claiming more than `u64::MAX` can't wrap into a
    /// small number.
    fn leg_vault_sum(&self, is_base: bool) -> u128;

    /// True when `leader` leads an **open** vault on this market — an
    /// occupied sector that is frozen or not tombstoned.
    ///
    /// The one-vault-per-leader rule. The maker bot keys its fills per
    /// market, not per vault, so a second vault under the same leader
    /// would silently clobber its inventory accounting. A frozen vault
    /// counts until Reclaim, so while outside depositors hold shares a
    /// leader key frozen for misbehaving can't open a fresh vault on the
    /// same market and keep quoting for the price of a create fee (the
    /// rule is per key) — tombstoned or not, since `close_vault` doesn't
    /// refuse a frozen vault and would otherwise launder the freeze. A
    /// sole-holder leader can drain (closing first is optional), reclaim
    /// and re-create for one fee; that is deliberate (pinned by
    /// `frozen_leader_may_reenter_once_the_sector_is_reclaimed`). An unfrozen
    /// tombstone doesn't count: a stranded depositor on it (reclaimed only
    /// on the last draining withdraw) must not lock a leader who closed
    /// voluntarily out of the market. A reclaimed sector (leader zeroed)
    /// frees the leader either way.
    ///
    /// Shared by the two paths that can seat a key as a leader —
    /// `create_vault` (the override path included) and `set_leader` — so
    /// the rule can't drift between them. O(slab) on a cold path: the
    /// active set is capped (at most `MAX_VAULTS_PER_MARKET_BOUND`), and
    /// tombstoned and free sectors add to the slab beyond it.
    fn leads_open_vault(&self, leader: &Address) -> bool;

    /// True when an occupied sector other than `except` carries a name
    /// that collides with `name` under [`super::names_collide`] — the
    /// per-market uniqueness rule. Every occupied sector counts — active,
    /// frozen and tombstoned (the last two are blank unless an admin
    /// override named them); an unset `name`
    /// never collides. `except` is the sector being renamed, so a vault
    /// may re-case its own name; [`super::NULL_SECTOR`] on create.
    ///
    /// Shared by every name writer, walking the slab the way
    /// [`Self::leads_open_vault`] does.
    fn name_taken(&self, name: &[u8; VAULT_NAME_LEN], except: u32) -> bool;
}

impl VaultAccess for Market {
    #[inline(always)]
    fn read_vault(&self, sector: u32) -> Result<&Vault> {
        self.as_slice()
            .get(sector as usize)
            .ok_or_else(|| DropsetError::InvalidSectorIndex.into())
    }

    #[inline(always)]
    fn mutate_vault(&mut self, sector: u32) -> Result<&mut Vault> {
        self.as_mut_slice()
            .get_mut(sector as usize)
            .ok_or_else(|| DropsetError::InvalidSectorIndex.into())
    }

    fn leg_vault_sum(&self, is_base: bool) -> u128 {
        let mut sum: u128 = 0;
        for v in self.as_slice() {
            let leg = if is_base {
                v.base_atoms.get()
            } else {
                v.quote_atoms.get()
            };
            sum = sum.saturating_add(leg as u128);
        }
        sum
    }

    fn leads_open_vault(&self, leader: &Address) -> bool {
        self.as_slice().iter().any(|v| {
            v.is_occupied()
                && address_eq(&v.leader, leader)
                && (v.frozen.get() || !v.tombstoned.get())
        })
    }

    fn name_taken(&self, name: &[u8; VAULT_NAME_LEN], except: u32) -> bool {
        self.as_slice()
            .iter()
            .enumerate()
            .any(|(i, v)| i as u32 != except && v.is_occupied() && names_collide(name, &v.name))
    }
}

// ── VaultAccess bounds path ──────────────────────────────────────
//
// The accessor's whole job is to convert the slab's panicking `[idx]`
// index into a graceful `InvalidSectorIndex`. These pin the in-range
// borrow and the one-past-the-end rejection for both the shared and
// exclusive paths.
#[cfg(test)]
mod tests {
    use super::super::test_support::{load_market, setup, SECTORS};
    use super::super::NULL_SECTOR;
    use super::*;

    #[test]
    fn read_vault_returns_in_range_sector() {
        let buf = setup();
        let mut market = load_market(&buf);
        // Stamp a sentinel so we can confirm the borrow lands on the
        // requested sector rather than a neighbor.
        market.as_mut_slice()[2].base_atoms = 7777u64.into();
        let v = market.read_vault(2).expect("in-range sector must borrow");
        assert_eq!(v.base_atoms.get(), 7777);
    }

    #[test]
    fn read_vault_rejects_out_of_range_sector() {
        let buf = setup();
        let market = load_market(&buf);
        // `Vault` isn't `Debug`, so unwrap the error via `.err()` rather
        // than `expect_err` (which would format the `Ok` value).
        let expected: ProgramError = DropsetError::InvalidSectorIndex.into();
        // Index `SECTORS` is one past the slab tail.
        assert_eq!(market.read_vault(SECTORS).err().unwrap(), expected);
        // `NULL_SECTOR` is the worst case — must reject, not wrap.
        assert_eq!(market.read_vault(NULL_SECTOR).err().unwrap(), expected);
    }

    #[test]
    fn mutate_vault_returns_in_range_sector() {
        let buf = setup();
        let mut market = load_market(&buf);
        market
            .mutate_vault(1)
            .expect("in-range sector must borrow")
            .quote_atoms = 4242u64.into();
        assert_eq!(market.as_slice()[1].quote_atoms.get(), 4242);
    }

    #[test]
    fn mutate_vault_rejects_out_of_range_sector() {
        let buf = setup();
        let mut market = load_market(&buf);
        let expected: ProgramError = DropsetError::InvalidSectorIndex.into();
        assert_eq!(market.mutate_vault(SECTORS).err().unwrap(), expected);
    }
}
