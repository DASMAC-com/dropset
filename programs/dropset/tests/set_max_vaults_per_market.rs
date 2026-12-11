//! `set_max_vaults_per_market` integration tests — the admin write and its
//! event, the non-admin refusal, the `1..=MAX_VAULTS_PER_MARKET_BOUND`
//! bound, and `create_vault` honoring a lowered and a raised cap.

mod common;

use anchor_v2_testing::{Keypair, Signer};
use common::fixture::Fixture;
use common::{assert_program_error, events, SIGNER_FUNDING_LAMPORTS};
use dropset::{DropsetError, DEFAULT_MAX_VAULTS_PER_MARKET, MAX_VAULTS_PER_MARKET_BOUND};

/// Open `n` vaults, each under its own leader (one live vault per leader
/// per market).
fn open_vaults(f: &mut Fixture, n: u32) {
    for i in 0..n {
        f.create_vault(i, f.authority.pubkey(), false, Keypair::new().pubkey())
            .expect("vault within cap");
    }
}

#[test]
fn admin_sets_the_cap_and_emits_the_change() {
    let mut f = Fixture::bootstrap();
    let admin = f.authority.insecure_clone();
    let meta = f
        .set_max_vaults_per_market_meta(&admin, 4)
        .expect("admin sets the cap");

    assert_eq!(f.registry_header().max_vaults_per_market, 4);
    let ev = events::set_max_vaults_per_market(&meta);
    assert_eq!(ev.old_max_vaults_per_market, DEFAULT_MAX_VAULTS_PER_MARKET);
    assert_eq!(ev.max_vaults_per_market, 4);
}

#[test]
fn non_admin_is_refused() {
    let mut f = Fixture::bootstrap();
    let outsider = f.funded_keypair(SIGNER_FUNDING_LAMPORTS);
    let err = f
        .set_max_vaults_per_market(&outsider, 4)
        .expect_err("a non-admin must not move the cap");
    assert_program_error(&err, DropsetError::Unauthorized);
    assert_eq!(
        f.registry_header().max_vaults_per_market,
        DEFAULT_MAX_VAULTS_PER_MARKET
    );
}

#[test]
fn zero_and_over_bound_are_refused() {
    let mut f = Fixture::bootstrap();
    let admin = f.authority.insecure_clone();
    for bad in [0, MAX_VAULTS_PER_MARKET_BOUND + 1, u8::MAX] {
        let err = f
            .set_max_vaults_per_market(&admin, bad)
            .expect_err("an out-of-bound cap must reject");
        assert_program_error(&err, DropsetError::InvalidMaxVaultsPerMarket);
    }
    // Both edges of the bound are accepted.
    f.set_max_vaults_per_market(&admin, 1)
        .expect("a cap of one is in bound");
    f.set_max_vaults_per_market(&admin, MAX_VAULTS_PER_MARKET_BOUND)
        .expect("the bound itself is in bound");
    assert_eq!(
        f.registry_header().max_vaults_per_market,
        MAX_VAULTS_PER_MARKET_BOUND
    );
}

#[test]
fn create_vault_honors_a_lowered_then_raised_cap() {
    let mut f = Fixture::bootstrap();
    let admin = f.authority.insecure_clone();
    open_vaults(&mut f, 3);

    // Lowering below the active count is allowed and closes nothing.
    f.set_max_vaults_per_market(&admin, 2)
        .expect("lowering below the active count is allowed");
    assert_eq!(f.market_header().active_count.get(), 3, "vaults stay open");
    let err = f
        .create_vault(3, f.authority.pubkey(), false, Keypair::new().pubkey())
        .expect_err("over the lowered cap");
    assert_program_error(&err, DropsetError::VaultCapExceeded);

    // At the count, still refused: the check is `active < cap`.
    f.set_max_vaults_per_market(&admin, 3)
        .expect("cap at the active count");
    let err = f
        .create_vault(3, f.authority.pubkey(), false, Keypair::new().pubkey())
        .expect_err("at the cap");
    assert_program_error(&err, DropsetError::VaultCapExceeded);

    // Raised past the count, the next vault opens, and the one after
    // meets the new cap.
    f.set_max_vaults_per_market(&admin, 4)
        .expect("raise the cap");
    f.create_vault(3, f.authority.pubkey(), false, Keypair::new().pubkey())
        .expect("under the raised cap");
    assert_eq!(f.market_header().active_count.get(), 4);
    let err = f
        .create_vault(4, f.authority.pubkey(), false, Keypair::new().pubkey())
        .expect_err("at the raised cap");
    assert_program_error(&err, DropsetError::VaultCapExceeded);
}
