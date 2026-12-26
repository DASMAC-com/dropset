//! A vault whose high-water mark is saturated at `u64::MAX`: no realize
//! mints a performance fee, the outside deposit is refused with its own
//! error, and both voluntary withdrawals and the leader's own deposit stay
//! open.
//!
//! The ratio is reached by state setup ([`Fixture::raise_inventory`]), not
//! by trading a vault up to it.

mod common;

use anchor_v2_testing::Signer;
use common::{
    events,
    fixture::{ref_price, Fixture},
};
use dropset::{DropsetError, RealizeEvent, Q32_32_ONE};
use solana_keypair::Keypair;

/// 10% of gains, in ppm.
const TEN_PCT: u32 = 100_000;
/// 20% of gains, in ppm.
const TWENTY_PCT: u32 = 200_000;
/// Atoms per leg the leader seeds, so also the shares the seed mints. Large
/// enough that a fee charged past the ceiling would mint whole shares: with
/// a handful it would floor to zero, and minting nothing would prove nothing.
const LEADER_SHARES: u64 = 40;
/// Atoms per leg alice deposits at a value per share of one, so also hers.
const ALICE_SHARES: u64 = 20;
/// Atoms per leg behind each share once the vault is raised: twice the
/// 2^32 a Q32.32 mark can hold.
const ATOMS_PER_SHARE: u64 = 1 << 33;

/// An open vault on a 10% fee, led by a distinct leader and holding one
/// outside depositor, at a value per share of one. Returns
/// `(leader, alice)`.
fn open_vault(f: &mut Fixture) -> (Keypair, Keypair) {
    let admin = f.authority.insecure_clone();
    let leader = f.funded_keypair(10 * common::SIGNER_FUNDING_LAMPORTS);
    f.create_vault(TEN_PCT, leader.pubkey(), true, leader.pubkey())
        .expect("create_vault");
    f.set_reference_price(&leader, 0, ref_price(), 0)
        .expect("set_reference_price");
    f.deposit_leader_as(
        &leader,
        0,
        LEADER_SHARES,
        LEADER_SHARES,
        LEADER_SHARES,
        LEADER_SHARES,
    )
    .expect("seed");
    f.set_outside_deposits_approved(&admin, 0, true)
        .expect("admin approves");
    let alice = f.funded_depositor(2 * ATOMS_PER_SHARE, 2 * ATOMS_PER_SHARE);
    f.deposit(&alice, 0, ALICE_SHARES, 0, ALICE_SHARES, ALICE_SHARES)
        .expect("alice enters below the ceiling");
    (leader, alice)
}

/// One share's worth of outside deposit into the raised vault.
fn deposit_one_share(f: &mut Fixture, depositor: &Keypair) -> Result<(), String> {
    f.svm.expire_blockhash();
    f.deposit(
        depositor,
        0,
        ATOMS_PER_SHARE,
        0,
        ATOMS_PER_SHARE,
        ATOMS_PER_SHARE,
    )
}

/// Assert vault 0's mark is saturated and its share counts are exactly
/// these, so nothing was minted on the way.
fn assert_saturated(f: &Fixture, leader_shares: u64, total_shares: u64) {
    let v = f.vault(0);
    assert_eq!(v.hwm.get(), u64::MAX, "the mark is saturated");
    assert_eq!(v.leader_shares.get(), leader_shares);
    assert_eq!(v.total_shares.get(), total_shares);
    f.assert_treasury_invariant();
}

#[test]
fn a_saturated_vault_refuses_only_outside_deposits() {
    let mut f = Fixture::bootstrap();
    let (leader, alice) = open_vault(&mut f);
    let bob = f.funded_depositor(ATOMS_PER_SHARE, ATOMS_PER_SHARE);
    let mut leader_shares = LEADER_SHARES;
    let mut total_shares = LEADER_SHARES + ALICE_SHARES;
    f.raise_inventory(0, total_shares * ATOMS_PER_SHARE);
    assert_eq!(f.vault(0).hwm.get(), Q32_32_ONE, "nothing realized yet");

    // The deposit whose own realize crosses the ceiling is refused, and its
    // rollback leaves the stored mark where it was.
    let err = deposit_one_share(&mut f, &bob).expect_err("the crossing deposit");
    common::assert_program_error(&err, DropsetError::HighWaterMarkSaturated);
    assert_eq!(f.vault(0).hwm.get(), Q32_32_ONE);

    // A fee-rate set realizes across the ceiling and mints nothing.
    let meta = f
        .set_perf_fee_rate_meta(&leader, 0, TWENTY_PCT)
        .expect("set_perf_fee_rate");
    assert_eq!(events::count::<RealizeEvent>(&meta), 0);
    assert_saturated(&f, leader_shares, total_shares);

    // So does a leader withdrawal, against the mark already saturated.
    let meta = f
        .withdraw_leader_as_meta(&leader, 0, 1, ATOMS_PER_SHARE, ATOMS_PER_SHARE)
        .expect("withdraw_leader");
    assert_eq!(events::count::<RealizeEvent>(&meta), 0);
    leader_shares -= 1;
    total_shares -= 1;
    assert_saturated(&f, leader_shares, total_shares);

    // A new depositor and an existing one's top-off are both refused.
    for depositor in [&bob, &alice] {
        let err = deposit_one_share(&mut f, depositor).expect_err("outside deposit");
        common::assert_program_error(&err, DropsetError::HighWaterMarkSaturated);
    }
    assert!(f.vault_depositor(0, &bob.pubkey()).is_none());

    // The existing depositor withdraws a share at its full pro-rata slice.
    let meta = f
        .withdraw_meta(&alice, 0, 1, ATOMS_PER_SHARE, ATOMS_PER_SHARE)
        .expect("outside withdrawal");
    assert_eq!(events::count::<RealizeEvent>(&meta), 0);
    total_shares -= 1;
    assert_saturated(&f, leader_shares, total_shares);

    // And the leader can still add to their own vault.
    let meta = f
        .deposit_leader_as_meta(
            &leader,
            0,
            ATOMS_PER_SHARE,
            0,
            ATOMS_PER_SHARE,
            ATOMS_PER_SHARE,
        )
        .expect("deposit_leader");
    assert_eq!(events::count::<RealizeEvent>(&meta), 0);
    leader_shares += 1;
    total_shares += 1;
    assert_saturated(&f, leader_shares, total_shares);
}

#[test]
fn the_refusal_reads_the_stored_mark_alone() {
    // Value per share is one throughout, as in a vault that fell back after
    // reaching the ceiling: only the stored mark decides.
    let mut f = Fixture::bootstrap();
    let (_leader, alice) = open_vault(&mut f);

    f.poke_hwm(0, u64::MAX);
    f.svm.expire_blockhash();
    let err = f
        .deposit(&alice, 0, 1, 0, 1, 1)
        .expect_err("a saturated mark keeps the vault closed");
    common::assert_program_error(&err, DropsetError::HighWaterMarkSaturated);

    // One below it the vault is open.
    f.poke_hwm(0, u64::MAX - 1);
    f.svm.expire_blockhash();
    f.deposit(&alice, 0, 1, 0, 1, 1)
        .expect("an unsaturated mark admits the deposit");
}
