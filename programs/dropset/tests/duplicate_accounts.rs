//! Duplicate accounts on the swap, sweep, force-withdraw and close paths.
//! Anchor 2.0.0-rc.4 drops the dispatch-level duplicate-mutable check the
//! earlier Anchor commit had, which refused any two writable fields sharing
//! a key unless one was waived with `unsafe(dup)`. An alias is now refused
//! where two borrows of the account conflict, with `AccountBorrowFailed`, or
//! by the constraint or owner check it breaks. The aliases the old check
//! refused or allowed on these paths are sent here, and what each returns
//! now asserted.

mod common;

use anchor_v2_testing::{Keypair, Signer};
use common::fixture::Fixture;
use dropset::Price;
use solana_instruction::Instruction;

const SEED_BASE: u64 = 1_000_000;
const SEED_QUOTE: u64 = 1_085_000;
const BUY: u8 = 0;

/// The swap's account metas, by position in the `Swap` struct.
const TAKER_BASE_ATA: usize = 6;
const TAKER_QUOTE_ATA: usize = 7;
const MARKET_BASE_TREASURY: usize = 8;
const MARKET_QUOTE_TREASURY: usize = 9;
const PLATFORM_FEE_ATA: usize = 12;

fn assert_borrow_failed(result: Result<(), String>, alias: &str) {
    let err = result.expect_err(alias);
    assert!(
        err.contains("AccountBorrowFailed"),
        "{alias}: refused with {err}, not AccountBorrowFailed"
    );
}

/// A Buy on a seeded market, its taker and instruction.
fn buy(f: &mut Fixture, integrator: Option<&Keypair>) -> (Keypair, Instruction) {
    let taker = f.funded_depositor(0, 200_000);
    let bps = if integrator.is_some() {
        f.market_header().max_platform_fee_bps.get()
    } else {
        0
    };
    let fee_authority = integrator.map(Signer::pubkey);
    let ix = f.swap_ix_with_fee(
        &taker.pubkey(),
        BUY,
        100_000,
        Price::INFINITY.as_u32(),
        1,
        fee_authority.as_ref(),
        bps,
    );
    (taker, ix)
}

/// Allowed before through `unsafe(dup)` and now with no waiver: the swap
/// with no integrator passes the program id in the fee slots, the id the
/// event-CPI trailer also carries.
#[test]
fn a_swap_with_no_integrator_passes_the_program_id_in_three_slots() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let (taker, ix) = buy(&mut f, None);
    let program = ix.accounts[PLATFORM_FEE_ATA].pubkey;
    assert_eq!(
        ix.accounts.iter().filter(|m| m.pubkey == program).count(),
        3,
        "both fee slots and the trailer carry the program id"
    );
    f.send_ix(&taker, ix)
        .expect("the no-integrator swap settles");
}

/// Refused before by the duplicate check; each now fails its borrow.
#[test]
fn a_swap_aliasing_two_writable_token_accounts_fails_its_borrow() {
    for (alias, slot, from) in [
        (
            "taker quote ATA = taker base ATA",
            TAKER_QUOTE_ATA,
            TAKER_BASE_ATA,
        ),
        (
            "taker base ATA = market base treasury",
            TAKER_BASE_ATA,
            MARKET_BASE_TREASURY,
        ),
        (
            "market quote treasury = market base treasury",
            MARKET_QUOTE_TREASURY,
            MARKET_BASE_TREASURY,
        ),
    ] {
        let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
        let (taker, mut ix) = buy(&mut f, None);
        ix.accounts[slot].pubkey = ix.accounts[from].pubkey;
        assert_borrow_failed(f.send_ix(&taker, ix), alias);
        assert_eq!(
            f.vault(0).base_atoms.get(),
            SEED_BASE,
            "{alias}: vault untouched"
        );
    }
}

/// Allowed before through `unsafe(dup)`, with the ATA program the guard:
/// the fee aimed at the market's output treasury now fails its borrow
/// first, the treasury being the payout's source.
#[test]
fn a_fee_ata_aliasing_the_market_treasury_fails_its_borrow() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let integrator = f.funded_keypair(common::SIGNER_FUNDING_LAMPORTS);
    let (taker, mut ix) = buy(&mut f, Some(&integrator));
    ix.accounts[PLATFORM_FEE_ATA].pubkey = ix.accounts[MARKET_BASE_TREASURY].pubkey;
    let treasury = f.base_treasury;
    let before = f.token_balance(&treasury);
    assert_borrow_failed(f.send_ix(&taker, ix), "fee ATA = market base treasury");
    assert_eq!(
        f.token_balance(&treasury),
        before,
        "the treasury is untouched"
    );
}

/// Allowed before through `unsafe(dup)`, as a zero-fee swap paying the fee
/// to the taker: a taker naming itself the integrator derives its own
/// output ATA as the fee account, which now fails its borrow against the
/// payout to the same account.
#[test]
fn a_taker_naming_itself_the_integrator_fails_its_borrow() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let taker = f.funded_depositor(0, 200_000);
    let bps = f.market_header().max_platform_fee_bps.get();
    let ix = f.swap_ix_with_fee(
        &taker.pubkey(),
        BUY,
        100_000,
        Price::INFINITY.as_u32(),
        1,
        Some(&taker.pubkey()),
        bps,
    );
    assert_eq!(
        ix.accounts[PLATFORM_FEE_ATA].pubkey, ix.accounts[TAKER_BASE_ATA].pubkey,
        "the fee account is the taker's own output ATA"
    );
    assert_borrow_failed(f.send_ix(&taker, ix), "fee ATA = taker base ATA");
}

/// Refused before by the duplicate check; each treasury-close alias now
/// fails its borrow, and the treasury stays open.
#[test]
fn a_treasury_close_aliasing_its_accounts_fails_its_borrow() {
    for alias in [
        "token recipient = treasury",
        "rent recipient = treasury",
        "rent recipient = market",
    ] {
        let mut f = Fixture::bootstrap();
        let admin = f.authority.insecure_clone();
        let (mint, treasury, market) = (f.base_mint, f.base_treasury, f.market);
        let result = match alias {
            "token recipient = treasury" => {
                f.close_market_treasury_to(&admin, &mint, &treasury, &treasury, &admin.pubkey())
            }
            "rent recipient = treasury" => {
                f.close_market_treasury(&admin, &mint, &treasury, &treasury)
            }
            _ => f.close_market_treasury(&admin, &mint, &treasury, &market),
        };
        assert_borrow_failed(result, alias);
        assert!(
            f.svm.get_account(&treasury).is_some_and(|a| a.lamports > 0),
            "{alias}: the treasury stays open"
        );
    }
}

/// Refused before by the duplicate check: the market closed into itself is
/// now refused by its `close` constraint (`ConstraintClose`, 2011).
#[test]
fn a_market_closed_into_itself_fails_its_close_constraint() {
    let mut f = Fixture::bootstrap();
    let admin = f.authority.insecure_clone();
    close_treasuries(&mut f);
    let market = f.market;
    let err = f
        .close_market(&admin, &market)
        .expect_err("a market closed into itself");
    assert!(
        err.contains("Custom(2011)"),
        "refused with {err}, not ConstraintClose"
    );
}

/// Refused before by the duplicate check, now allowed: the registry is
/// writable on `close_market` and may take the market's rent itself. The
/// lamports stay in the program-owned registry, which only the admin's
/// `close_registry` pays out.
#[test]
fn a_market_closed_into_the_registry_pays_the_registry() {
    let mut f = Fixture::bootstrap();
    let admin = f.authority.insecure_clone();
    close_treasuries(&mut f);
    let (market, registry) = (f.market, f.registry);
    let lamports = |f: &Fixture, pk| f.svm.get_account(pk).map_or(0, |a| a.lamports);
    let (market_rent, registry_before) = (lamports(&f, &market), lamports(&f, &registry));
    f.close_market(&admin, &registry)
        .expect("the registry takes the rent");
    assert_eq!(lamports(&f, &market), 0, "the market is closed");
    assert_eq!(
        lamports(&f, &registry),
        registry_before + market_rent,
        "the registry holds the market's rent"
    );
}

/// Refused before by the duplicate check: a sweep paying the residual into
/// the treasury it reads now fails its borrow.
#[test]
fn a_sweep_into_its_own_treasury_fails_its_borrow() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let admin = f.authority.insecure_clone();
    let (mint, treasury) = (f.base_mint, f.base_treasury);
    let before = f.token_balance(&treasury);
    assert_borrow_failed(
        f.sweep_residual(&admin, &mint, &treasury, &treasury),
        "token recipient = treasury",
    );
    assert_eq!(
        f.token_balance(&treasury),
        before,
        "the treasury is untouched"
    );
}

/// Refused before by the duplicate check, now allowed: the admin
/// force-withdrawing the vault it leads names itself the leader, and the
/// leader's shares are paid to the admin, the vault's real leader.
#[test]
fn an_admin_force_withdrawing_its_own_vault_settles() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let admin = f.authority.insecure_clone();
    assert_eq!(
        f.vault(0).leader,
        admin.pubkey(),
        "the seeded vault is the admin's"
    );
    f.force_withdraw_leader(&admin, 0, &admin.pubkey())
        .expect("the admin withdraws its own leader shares");
    assert_eq!(
        f.vault(0).leader_shares.get(),
        0,
        "the leader shares are paid out"
    );
}

/// Refused before by the duplicate check; each registry-side close alias is
/// refused now: the fee vault drained into itself fails its borrow, its rent
/// paid to itself or to the registry fails the token program's owner check
/// (`IllegalOwner`), and the registry closed into itself fails its `close`
/// constraint (`ConstraintClose`, 2011).
#[test]
fn a_registry_close_aliasing_its_accounts_is_refused() {
    let mut f = Fixture::bootstrap();
    let admin = f.authority.insecure_clone();
    close_treasuries(&mut f);
    let rr = admin.pubkey();
    f.close_market(&admin, &rr).expect("the market closes");
    let (fee_mint, fee_vault, registry) = (f.fee_mint, f.registry_fee_treasury, f.registry);
    let tp = common::SPL_TOKEN_PROGRAM_ID;
    assert_borrow_failed(
        f.close_registry_fee_vault_to(&admin, &fee_mint, &tp, &fee_vault, &rr),
        "fee vault token recipient = fee vault",
    );
    for (alias, rent_recipient) in [
        ("fee vault rent recipient = fee vault", fee_vault),
        ("fee vault rent recipient = registry", registry),
    ] {
        let err = f
            .close_registry_fee_vault_to(&admin, &fee_mint, &tp, &rr, &rent_recipient)
            .expect_err(alias);
        assert!(err.contains("IllegalOwner"), "{alias}: refused with {err}");
    }
    let err = f
        .close_registry(&admin, &registry)
        .expect_err("a registry closed into itself");
    assert!(
        err.contains("Custom(2011)"),
        "refused with {err}, not ConstraintClose"
    );
}

/// Close both treasuries of an empty market to the admin.
fn close_treasuries(f: &mut Fixture) {
    let admin = f.authority.insecure_clone();
    for (mint, treasury) in [
        (f.base_mint, f.base_treasury),
        (f.quote_mint, f.quote_treasury),
    ] {
        f.close_market_treasury(&admin, &mint, &treasury, &admin.pubkey())
            .expect("an empty treasury closes");
    }
}
