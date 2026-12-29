//! An in-place program upgrade: accounts an earlier build wrote must load
//! and settle under the current one. Needs that build's `.so`, so it is
//! ignored and run by `make program-upgrade-check OLD_SO=<path>`.

mod common;

use anchor_v2_testing::Signer;
use common::fixture::Fixture;
use dropset::Price;

const BUY: u8 = 0;
const SELL: u8 = 1;

/// The earlier build's `.so`, named by `make program-upgrade-check`.
const OLD_SO_VAR: &str = "DROPSET_UPGRADE_FROM_SO";

/// The earlier build creates the registry, a market, a vault with a leader
/// and an outside depositor, and fills a take each way; the program is then
/// upgraded in place. No account's bytes move in the upgrade, and the
/// current build trades, deposits, withdraws, re-quotes, opens a second
/// vault and closes the first on what the earlier one wrote.
#[test]
#[ignore = "needs an earlier build; run by `make program-upgrade-check`"]
fn accounts_an_earlier_build_wrote_settle_after_the_upgrade() {
    let old_so = std::env::var(OLD_SO_VAR).expect("the earlier build's .so path");
    let mut f = Fixture::bootstrap_from(&old_so);
    let admin = f.authority.insecure_clone();
    let (leader, alice) = f.with_outside_depositor();
    let taker = f.funded_depositor(500_000, 500_000);
    let (up, down) = (Price::INFINITY.as_u32(), Price::ZERO.as_u32());
    let take = |f: &mut Fixture, side, limit, when: &str| {
        f.svm.expire_blockhash();
        let ix = f.swap_ix(&taker.pubkey(), side, 20_000, limit, 1);
        f.send_ix(&taker, ix)
            .unwrap_or_else(|e| panic!("side {side} {when}: {e}"));
    };
    take(&mut f, BUY, up, "before the upgrade");
    take(&mut f, SELL, down, "before the upgrade");

    let written = [f.registry, f.market];
    let bytes = |f: &Fixture| written.map(|pk| f.svm.get_account(&pk).expect("live").data);
    let before = bytes(&f);
    common::upgrade_to_default_build(&mut f.svm, &admin);
    assert_eq!(bytes(&f), before, "the upgrade rewrote an account");

    take(&mut f, BUY, up, "after the upgrade");
    take(&mut f, SELL, down, "after the upgrade");
    f.svm.expire_blockhash();
    f.swap_exact_in_meta(&taker, BUY, 20_000, up)
        .expect("swap_exact_in");
    f.deposit(&alice, 0, 10_000, 0, 200_000, 200_000)
        .expect("a deposit into the old vault");
    f.withdraw(&alice, 0, 5_000, 0, 0)
        .expect("a withdrawal from the old vault");
    let reference = Price::encode(10_900_000, 0).unwrap().as_u32();
    f.set_reference_price(&leader, 0, reference, 1)
        .expect("the leader re-quotes");
    take(&mut f, BUY, up, "on the new quote");
    f.create_vault(0, admin.pubkey(), false, admin.pubkey())
        .expect("a second vault on the old market");
    f.close_vault(&leader, 0).expect("the old vault closes");
    let shares = f.vault(0).leader_shares.get();
    f.withdraw_leader_as(&leader, 0, shares, 0, 0)
        .expect("the leader withdraws in full");
}
