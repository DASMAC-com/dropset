//! Duplicate accounts on the swap, deposit, withdraw, vault-fee, sweep and close paths.
//! Anchor 2.0.0-rc.4 drops the dispatch-level duplicate-mutable check the earlier Anchor
//! commit had, which refused a writable field sharing a key with any other unless one was
//! waived with `unsafe(dup)`. An alias is now refused where two borrows of the account
//! conflict, with `AccountBorrowFailed`, or by the constraint it breaks. The aliases the old
//! check refused or allowed on these paths are sent here, and what each returns now
//! asserted.

mod common;

use anchor_v2_testing::{Keypair, Signer};
use common::fixture::Fixture;
use dropset::Price;
use solana_instruction::Instruction;

const SEED_BASE: u64 = 1_000_000;
const SEED_QUOTE: u64 = 1_085_000;
const BUY: u8 = 0;

/// The swap's account metas, by position in the `Swap` struct.
const MARKET: usize = 1;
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

/// Refused before by the duplicate check: the fee aimed at another
/// writable swap account now fails its borrow. The taker's own output
/// account, which it can name legitimately, is the next test's.
#[test]
fn a_fee_ata_aliasing_a_writable_swap_account_fails_its_borrow() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let integrator = f.funded_keypair(common::SIGNER_FUNDING_LAMPORTS);
    let (taker, ix) = buy(&mut f, Some(&integrator));
    let treasury = f.base_treasury;
    let before = f.token_balance(&treasury);
    for from in [
        MARKET,
        TAKER_QUOTE_ATA,
        MARKET_BASE_TREASURY,
        MARKET_QUOTE_TREASURY,
    ] {
        let mut aliased = ix.clone();
        aliased.accounts[PLATFORM_FEE_ATA].pubkey = aliased.accounts[from].pubkey;
        assert_borrow_failed(
            f.send_ix(&taker, aliased),
            &format!("fee ATA = account {from}"),
        );
    }
    assert_eq!(
        f.token_balance(&treasury),
        before,
        "the treasury is untouched"
    );
}

/// Refused before by the duplicate check: a taker naming itself the
/// integrator derives its own output ATA as the fee account, which now
/// fails its borrow against the payout to the same account.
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
    let (base_ata, quote_ata) = (f.base_ata(&admin.pubkey()), f.quote_ata(&admin.pubkey()));
    let before = (f.token_balance(&base_ata), f.token_balance(&quote_ata));
    f.force_withdraw_leader(&admin, 0, &admin.pubkey())
        .expect("the admin withdraws its own leader shares");
    assert_eq!(
        (f.token_balance(&base_ata), f.token_balance(&quote_ata)),
        (before.0 + SEED_BASE, before.1 + SEED_QUOTE),
        "the admin is paid the whole vault"
    );
    assert_eq!(
        f.vault(0).leader_shares.get(),
        0,
        "the leader shares are paid out"
    );
}

/// Refused before by the duplicate check: the fee vault drained into itself,
/// or its rent paid to itself or to the registry, now fails its borrow, and
/// the registry closed into itself fails its `close` constraint
/// (`ConstraintClose`, 2011). The same closes without the alias settle,
/// so each refusal is the alias's.
#[test]
fn a_registry_close_aliasing_its_accounts_is_refused() {
    let mut f = Fixture::bootstrap();
    let admin = f.authority.insecure_clone();
    close_treasuries(&mut f);
    let wallet = admin.pubkey();
    f.close_market(&admin, &wallet).expect("the market closes");
    let (fee_mint, fee_vault, registry) = (f.fee_mint, f.registry_fee_treasury, f.registry);
    let tp = common::SPL_TOKEN_PROGRAM_ID;
    let recipient = f.create_ata_for(&wallet, &fee_mint, &tp);
    for (alias, token_recipient, rent_recipient) in [
        ("token recipient = fee vault", fee_vault, wallet),
        ("rent recipient = fee vault", recipient, fee_vault),
        ("rent recipient = registry", recipient, registry),
    ] {
        assert_borrow_failed(
            f.close_registry_fee_vault_to(
                &admin,
                &fee_mint,
                &tp,
                &token_recipient,
                &rent_recipient,
            ),
            alias,
        );
    }
    f.close_registry_fee_vault_to(&admin, &fee_mint, &tp, &recipient, &wallet)
        .expect("the fee vault closes with no alias");
    let err = f
        .close_registry(&admin, &registry)
        .expect_err("a registry closed into itself");
    assert!(
        err.contains("Custom(2011)"),
        "refused with {err}, not ConstraintClose"
    );
    f.close_registry(&admin, &wallet)
        .expect("the registry closes to the admin");
}

/// Refused before by the duplicate check: a create-vault fee paid out of
/// the fee treasury it is paid into would waive the fee, and now fails its
/// borrow. `payer_fee_source` is unchecked, so nothing else pins it.
#[test]
fn a_vault_fee_paid_from_the_fee_treasury_fails_its_borrow() {
    const PAYER_FEE_SOURCE: usize = 5;
    const REGISTRY_FEE_TREASURY: usize = 6;
    let mut f = Fixture::bootstrap();
    let payer = f.funded_keypair(10 * common::SIGNER_FUNDING_LAMPORTS);
    let key = payer.pubkey();
    let honest = f.create_vault_as_ix(&payer, 0, key, false, Default::default());
    let mut aliased = honest.clone();
    aliased.accounts[PAYER_FEE_SOURCE].pubkey = aliased.accounts[REGISTRY_FEE_TREASURY].pubkey;
    let treasury = f.registry_fee_treasury;
    let before = f.token_balance(&treasury);
    assert_borrow_failed(f.send_ix(&payer, aliased), "fee source = fee treasury");
    assert_eq!(f.token_balance(&treasury), before, "no fee moved");
    f.send_ix(&payer, honest).expect("the paid vault opens");
    assert!(f.token_balance(&treasury) > before, "the fee is paid");
}

/// Refused before by the duplicate check: a deposit or withdrawal aliasing
/// two of its writable token accounts now fails its borrow. The same
/// instruction with distinct accounts settles.
#[test]
fn a_deposit_or_withdrawal_aliasing_two_token_accounts_fails_its_borrow() {
    // Both instructions place these four at the same positions.
    const SIGNER_BASE: usize = 7;
    const SIGNER_QUOTE: usize = 8;
    const BASE_TREASURY: usize = 9;
    const QUOTE_TREASURY: usize = 10;
    let mut f = Fixture::bootstrap();
    let (_, alice) = f.with_outside_depositor();
    let deposit = f.deposit_ix(&alice.pubkey(), 0, 10_000, 0, 200_000, 200_000);
    let withdraw = f.withdraw_ix(&alice.pubkey(), 0, 1_000, 0, 0);
    for (name, ix) in [("deposit", deposit), ("withdraw", withdraw)] {
        for (slot, from) in [
            (SIGNER_BASE, BASE_TREASURY),
            (SIGNER_QUOTE, QUOTE_TREASURY),
            (SIGNER_BASE, SIGNER_QUOTE),
            (QUOTE_TREASURY, BASE_TREASURY),
        ] {
            let mut aliased = ix.clone();
            aliased.accounts[slot].pubkey = aliased.accounts[from].pubkey;
            assert_borrow_failed(
                f.send_ix(&alice, aliased),
                &format!("{name}: account {slot} = account {from}"),
            );
        }
        f.send_ix(&alice, ix)
            .unwrap_or_else(|e| panic!("the {name} with distinct accounts: {e}"));
    }
}

/// Refused before by the duplicate check: `swap_exact_in`, whose taker
/// accounts are not pinned to ATAs, fails its borrow on each alias of two
/// writable token accounts. The same take with distinct accounts settles.
#[test]
fn an_exact_in_swap_aliasing_two_token_accounts_fails_its_borrow() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let taker = f.funded_depositor(0, 200_000);
    let limit = Price::INFINITY.as_u32();
    let ix = f.swap_exact_in_ix(&taker.pubkey(), BUY, 100_000, limit);
    for (slot, from) in [
        (TAKER_BASE_ATA, MARKET_BASE_TREASURY),
        (TAKER_QUOTE_ATA, MARKET_QUOTE_TREASURY),
        (TAKER_QUOTE_ATA, TAKER_BASE_ATA),
        (MARKET_QUOTE_TREASURY, MARKET_BASE_TREASURY),
    ] {
        let mut aliased = ix.clone();
        aliased.accounts[slot].pubkey = aliased.accounts[from].pubkey;
        assert_borrow_failed(
            f.send_ix(&taker, aliased),
            &format!("account {slot} = account {from}"),
        );
    }
    f.send_ix(&taker, ix)
        .expect("the take with distinct accounts settles");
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
