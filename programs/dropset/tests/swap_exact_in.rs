//! `swap_exact_in` integration tests — the all-or-nothing take a router
//! calls. Each fill scenario runs both instructions from one fixture
//! snapshot: `swap_exact_in` must fill the whole input or error, and `swap`
//! on the identical state must keep its own fill-what-it-can, soft-revert
//! behavior, which is what pins that sharing the walk changed nothing. The
//! account-check and overflow tests run `swap_exact_in` alone.

mod common;

use anchor_v2_testing::{Keypair, Signer};
use common::fixture::{simple_profile, Fixture};
use common::{assert_instruction_error, assert_program_error, create_token_account};
use dropset::{DropsetError, Price};
use solana_pubkey::Pubkey;

const SEED_BASE: u64 = 1_000_000;
const SEED_QUOTE: u64 = 1_085_000;
const BUY: u8 = 0;
const SELL: u8 = 1;

/// The taker's `(base, quote)` ATA balances.
fn balances(f: &Fixture, taker: &Pubkey) -> (u64, u64) {
    (
        f.token_balance(&f.base_ata(taker)),
        f.token_balance(&f.quote_ata(taker)),
    )
}

/// Everything a take can move: the taker's two balances, the vault's two
/// legs, both treasuries and the market nonce.
fn state(f: &Fixture, taker: &Pubkey) -> [u64; 7] {
    let (b, q) = balances(f, taker);
    let v = f.vault(0);
    [
        b,
        q,
        v.base_atoms.get(),
        v.quote_atoms.get(),
        f.token_balance(&f.base_treasury),
        f.token_balance(&f.quote_treasury),
        f.market_header().nonce.get(),
    ]
}

/// One arm's send result.
type Sent = Result<litesvm::types::TransactionMetadata, String>;

/// Run `swap_exact_in`, then rewind and run `swap` (with `min_out = 0`) on
/// the identical state. Returns each arm's result and the state after it,
/// leaving the fixture at the `swap` arm's outcome.
fn both(
    f: &mut Fixture,
    taker: &Keypair,
    side: u8,
    amount_in: u64,
    limit: u32,
) -> (Sent, [u64; 7], Sent, [u64; 7]) {
    let snapshot = f.svm.clone();
    let exact = f.swap_exact_in_meta(taker, side, amount_in, limit);
    let exact_state = state(f, &taker.pubkey());
    f.svm = snapshot;
    let swap = f.swap_meta(taker, side, amount_in, limit, 0);
    let swap_state = state(f, &taker.pubkey());
    (exact, exact_state, swap, swap_state)
}

#[test]
fn a_full_fill_succeeds_and_matches_swap_leg_for_leg() {
    for side in [BUY, SELL] {
        let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
        let taker = f.funded_depositor(200_000, 200_000);
        let before = state(&f, &taker.pubkey());
        let limit = if side == BUY {
            Price::INFINITY
        } else {
            Price::ZERO
        };
        let (exact, exact_state, swap, swap_state) =
            both(&mut f, &taker, side, 100_000, limit.as_u32());
        let exact = exact.expect("swap_exact_in fills a book deep enough");
        let swap = swap.expect("swap fills the same book");

        // The whole input left the taker.
        let spent = if side == BUY {
            before[1] - exact_state[1]
        } else {
            before[0] - exact_state[0]
        };
        assert_eq!(spent, 100_000, "side {side}: the whole amount_in is spent");
        // On a fill the budget caps, `swap` spends the same input, pays the
        // same output and moves the book identically, and both emit the
        // same events byte for byte.
        assert_eq!(exact_state, swap_state, "side {side}: same settlement");
        assert!(!common::events::fills(&exact).is_empty());
        assert_eq!(
            common::events::event_payloads(&exact),
            common::events::event_payloads(&swap),
            "side {side}: same FillEvents as swap"
        );
    }
}

#[test]
fn a_book_that_runs_out_errors_and_moves_nothing() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let taker = f.funded_depositor(0, 5_000_000);
    let before = state(&f, &taker.pubkey());
    // ~1.09M quote buys the whole ask side; 5M cannot be filled.
    let (exact, exact_state, swap, swap_state) =
        both(&mut f, &taker, BUY, 5_000_000, Price::INFINITY.as_u32());

    assert_program_error(&exact.unwrap_err(), DropsetError::ExactInShortFill);
    assert_eq!(exact_state, before, "a short fill moves no tokens");

    // `swap` unchanged: it fills what the book holds and leaves the rest.
    swap.expect("swap partial-fills");
    assert!(swap_state[0] > 0, "swap paid out base");
    let spent = before[1] - swap_state[1];
    assert!(
        spent > 0 && spent < 5_000_000,
        "swap spends only what filled, {spent}"
    );
}

#[test]
fn a_limit_price_that_stops_the_walk_errors() {
    // Two 500k-base ask levels at ~1.0904 and ~1.0959. A 700k-quote Buy
    // capped at 1.0925 fills the first and is stopped before the second.
    let mut f = Fixture::seeded_two_ask_levels();
    let taker = f.funded_depositor(0, 1_000_000);
    let before = state(&f, &taker.pubkey());
    let limit = Price::encode(10_925_000, 0).unwrap().as_u32();
    let (exact, exact_state, swap, swap_state) = both(&mut f, &taker, BUY, 700_000, limit);

    assert_program_error(&exact.unwrap_err(), DropsetError::ExactInShortFill);
    assert_eq!(exact_state, before);

    // `swap` fills the first level only and keeps the change.
    let swap = swap.expect("swap fills up to the limit");
    assert_eq!(common::events::fills(&swap).len(), 1, "one level filled");
    let spent = before[1] - swap_state[1];
    assert!(
        spent > 0 && spent < 700_000,
        "swap keeps the change, {spent}"
    );

    // A limit that crosses every level: `swap` soft-reverts to a no-op.
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let taker = f.funded_depositor(0, 200_000);
    let before = state(&f, &taker.pubkey());
    let tight = Price::encode(10_800_000, 0).unwrap().as_u32();
    let (exact, exact_state, swap, swap_state) = both(&mut f, &taker, BUY, 100_000, tight);
    assert_program_error(&exact.unwrap_err(), DropsetError::ExactInShortFill);
    assert_eq!(exact_state, before);
    swap.expect("swap returns Ok with no fill");
    assert_eq!(swap_state, before);
}

#[test]
fn expired_levels_error() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    f.set_liquidity_profile(
        &f.authority.insecure_clone(),
        0,
        simple_profile(5_000, 10_000, 1),
    )
    .expect("short-expiry profile");
    f.warp_unix(100);
    let taker = f.funded_depositor(0, 200_000);
    let before = state(&f, &taker.pubkey());
    let (exact, exact_state, swap, swap_state) =
        both(&mut f, &taker, BUY, 50_000, Price::INFINITY.as_u32());

    assert_program_error(&exact.unwrap_err(), DropsetError::ExactInShortFill);
    assert_eq!(exact_state, before);
    swap.expect("swap is Ok against an expired book");
    assert_eq!(swap_state, before, "swap fills nothing either");
}

/// A taker-owned token account at a non-ATA address on `mint`.
fn plain_account(f: &mut Fixture, owner: &Pubkey, is_base: bool) -> Pubkey {
    let payer = f.authority.insecure_clone();
    let (mint, program) = if is_base {
        (f.base_mint, f.base_token_program)
    } else {
        (f.quote_mint, f.quote_token_program)
    };
    create_token_account(&mut f.svm, &payer, &mint, owner, &program)
}

#[test]
fn a_taker_owned_non_associated_account_succeeds() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let taker = f.funded_keypair(10 * common::SIGNER_FUNDING_LAMPORTS);
    let base = plain_account(&mut f, &taker.pubkey(), true);
    let quote = plain_account(&mut f, &taker.pubkey(), false);
    assert_ne!(quote, f.quote_ata(&taker.pubkey()));
    f.mint_leg(false, &quote, 100_000);

    let ix = f.swap_exact_in_ix_with(
        &taker.pubkey(),
        &base,
        &quote,
        BUY,
        100_000,
        Price::INFINITY.as_u32(),
    );
    f.send_ix(&taker, ix)
        .expect("a plain token account owned by the taker is accepted");
    assert_eq!(f.token_balance(&quote), 0, "the whole input spent");
    assert!(
        f.token_balance(&base) > 0,
        "output landed in the plain account"
    );
}

#[test]
fn a_token_account_owned_by_someone_else_or_on_the_wrong_mint_is_refused() {
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let taker = f.funded_depositor(200_000, 200_000);
    let other = f.funded_depositor(200_000, 200_000);
    let own_base = f.base_ata(&taker.pubkey());
    let own_quote = f.quote_ata(&taker.pubkey());
    let limit = Price::INFINITY.as_u32();

    // Anchor v2's `token::mint` and `token::authority` constraints both
    // fail with `InvalidAccountData` (anchor-spl's `token_interface`), so
    // the control is the same instruction over the taker's own accounts,
    // which `a_full_fill_succeeds_and_matches_swap_leg_for_leg` fills.
    //
    // The quote account belongs to `other`: refused, though the taker signs.
    let foreign_quote = f.quote_ata(&other.pubkey());
    let ix = f.swap_exact_in_ix_with(
        &taker.pubkey(),
        &own_base,
        &foreign_quote,
        BUY,
        50_000,
        limit,
    );
    let err = f.send_ix(&taker, ix).unwrap_err();
    assert_instruction_error(&err, "InvalidAccountData");

    // The base account belongs to `other`. On a Buy it is the output
    // destination, which the token program would accept from the treasury,
    // so the `token::authority` constraint is the only thing refusing it.
    let foreign_base = f.base_ata(&other.pubkey());
    let ix = f.swap_exact_in_ix_with(
        &taker.pubkey(),
        &foreign_base,
        &own_quote,
        BUY,
        50_000,
        limit,
    );
    let err = f.send_ix(&taker, ix).unwrap_err();
    assert_instruction_error(&err, "InvalidAccountData");

    // A taker-owned account on the base mint in the quote slot: wrong mint.
    // Both fixture legs are classic SPL, so token program and owner match
    // and only `token::mint` can refuse it.
    let wrong = plain_account(&mut f, &taker.pubkey(), true);
    let ix = f.swap_exact_in_ix_with(&taker.pubkey(), &own_base, &wrong, BUY, 50_000, limit);
    let err = f.send_ix(&taker, ix).unwrap_err();
    assert_instruction_error(&err, "InvalidAccountData");

    assert_eq!(f.token_balance(&own_quote), 200_000, "nothing moved");
    assert_eq!(f.token_balance(&foreign_quote), 200_000, "nothing moved");
    assert_eq!(f.token_balance(&foreign_base), 200_000, "nothing moved");
}

#[test]
fn a_nonce_overflow_errors_with_math_overflow() {
    // `swap`'s own overflow tests cover the walk; this pins that
    // `swap_exact_in` keeps `MathOverflow` rather than reporting the
    // stopped walk as a short fill.
    let mut f = Fixture::seeded(SEED_BASE, SEED_QUOTE);
    let taker = f.funded_depositor(0, 200_000);
    f.poke_nonce(u64::MAX);
    let before = state(&f, &taker.pubkey());
    let err = f
        .swap_exact_in_meta(&taker, BUY, 50_000, Price::INFINITY.as_u32())
        .unwrap_err();
    assert_program_error(&err, DropsetError::MathOverflow);
    assert_eq!(state(&f, &taker.pubkey()), before);
}
