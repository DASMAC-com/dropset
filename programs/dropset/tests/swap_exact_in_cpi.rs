//! `swap_exact_in` under a calling program, the shape a router takes. The
//! test-only `cpi_caller.so` (programs/cpi-caller, built by `make program`)
//! forwards the take by CPI with its own derived account as the taker,
//! signing with its seeds, over plain token accounts that the derived
//! account owns and that are not its associated ones.
//!
//! On the ten-vault cold book (`common::cold_book`), it records the compute
//! a 1-leg and a [`MAX_LEGS_PER_SWAP`]-leg take cost under the caller, and
//! that the capped take still completes there, within the 32 KiB default
//! program heap. Then, directly, it pins that the leg cap ends in
//! `ExactInShortFill`.

mod common;

use anchor_v2_testing::{Keypair, Signer};
use common::cold_book::{send_at_max_cu, ten_vault_book, VAULTS};
use common::fixture::Fixture;
use common::{assert_program_error, create_token_account, PROGRAM_ID};
use dropset::{DropsetError, Price, MAX_LEGS_PER_SWAP};
use dropset_sdk::SWAP_COMPUTE_UNIT_LIMIT;
use litesvm::types::TransactionMetadata;
use solana_instruction::{AccountMeta, Instruction};
use solana_pubkey::Pubkey;

const BUY: u8 = 0;
const SELL: u8 = 1;
const CALLER_SO_PATH: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../target/deploy/cpi_caller.so"
);
/// Where the test loads the caller. It has no keypair and no declared id,
/// so any address works; this one is only recognizable in a log.
const CALLER_ID: Pubkey = Pubkey::new_from_array([0xCA; 32]);
/// The caller's taker seed (`TAKER_SEED` in programs/cpi-caller).
const TAKER_SEED: &[u8] = b"taker";
/// What the derived taker is funded with on each leg: the cold book's own
/// taker's balances, enough to sweep either side.
const CALLER_BASE: u64 = 20_000_000;
const CALLER_QUOTE: u64 = 50_000_000;
/// An input one level of one vault covers, so it fills one leg.
const ONE_LEG_IN: u64 = 10_000;

/// The caller's derived taker and the plain token accounts it owns.
struct Caller {
    taker: Pubkey,
    bump: u8,
    base: Pubkey,
    quote: Pubkey,
}

/// Load the calling program into `f` and fund its derived taker on both
/// legs through token accounts that are not the taker's associated ones.
fn install_caller(f: &mut Fixture) -> Caller {
    let so = std::fs::read(CALLER_SO_PATH).expect("cpi_caller.so (run `make program`)");
    f.svm
        .add_program(CALLER_ID, &so)
        .expect("load the calling program");
    let (taker, bump) = Pubkey::find_program_address(&[TAKER_SEED], &CALLER_ID);
    let payer = f.authority.insecure_clone();
    let (base_mint, quote_mint) = (f.base_mint, f.quote_mint);
    let (base_program, quote_program) = (f.base_token_program, f.quote_token_program);
    let base = create_token_account(&mut f.svm, &payer, &base_mint, &taker, &base_program);
    let quote = create_token_account(&mut f.svm, &payer, &quote_mint, &taker, &quote_program);
    assert_ne!(base, f.base_ata(&taker), "a plain account, not the ATA");
    f.mint_leg(true, &base, CALLER_BASE);
    f.mint_leg(false, &quote, CALLER_QUOTE);
    Caller {
        taker,
        bump,
        base,
        quote,
    }
}

/// A `swap_exact_in` wrapped in the caller's instruction: dropset's program
/// account, then the 13 accounts with the derived taker no longer a
/// transaction signer (the caller signs for it), then the bump and the
/// inner data.
fn via_caller(f: &Fixture, c: &Caller, side: u8, amount_in: u64, limit: u32) -> Instruction {
    let inner = f.swap_exact_in_ix_with(&c.taker, &c.base, &c.quote, side, amount_in, limit);
    let mut accounts = vec![AccountMeta::new_readonly(PROGRAM_ID, false)];
    accounts.extend(inner.accounts.into_iter().map(|mut meta| {
        meta.is_signer = false;
        meta
    }));
    let mut data = vec![c.bump];
    data.extend(inner.data);
    Instruction {
        program_id: CALLER_ID,
        accounts,
        data,
    }
}

/// The compute `program` reported for its outermost invocation in `meta`:
/// the last `consumed` line naming it, since a nested invocation's line
/// (dropset's own event self-CPI) closes first.
fn consumed_by(meta: &TransactionMetadata, program: &Pubkey) -> u64 {
    let prefix = format!("Program {program} consumed ");
    let line = meta
        .logs
        .iter()
        .rev()
        .find_map(|l| l.strip_prefix(&prefix))
        .unwrap_or_else(|| panic!("no consumed line for {program}"));
    line.split(' ').next().unwrap().parse().unwrap()
}

/// The side's whole-book budget and walk-everything limit.
fn sweep(side: u8) -> (u64, u32) {
    if side == BUY {
        (CALLER_QUOTE, Price::INFINITY.as_u32())
    } else {
        (CALLER_BASE, Price::ZERO.as_u32())
    }
}

/// The caller's balance on `side`'s input leg.
fn input_balance(f: &Fixture, c: &Caller, side: u8) -> u64 {
    f.token_balance(if side == BUY { &c.quote } else { &c.base })
}

/// One take's readings under the caller.
struct Reading {
    legs: usize,
    /// The whole transaction, the budget instruction included.
    tx_cu: u64,
    /// The caller's invocation, dropset's included.
    caller_cu: u64,
    /// Dropset's invocation alone.
    dropset_cu: u64,
    /// The same take sent directly by an ordinary signer.
    direct_cu: u64,
}

/// Take `amount_in` on `side` under the caller on a fresh cold book, then
/// the same take directly on the same snapshot. Panics unless both fill
/// the whole input.
fn take_under_caller(side: u8, amount_in: u64) -> Reading {
    let (mut f, payer) = ten_vault_book();
    let caller = install_caller(&mut f);
    let (_, limit) = sweep(side);
    let snapshot = f.svm.clone();

    let before = input_balance(&f, &caller, side);
    let ix = via_caller(&f, &caller, side, amount_in, limit);
    let meta = send_at_max_cu(&mut f, &payer, ix)
        .unwrap_or_else(|e| panic!("side {side}: {amount_in} under the caller failed: {e}"));
    assert_eq!(
        before - input_balance(&f, &caller, side),
        amount_in,
        "side {side}: the whole input is spent"
    );
    let reading_legs = common::events::fills(&meta).len();

    f.svm = snapshot;
    let direct = f.swap_exact_in_ix(&payer.pubkey(), side, amount_in, limit);
    let direct = send_at_max_cu(&mut f, &payer, direct)
        .unwrap_or_else(|e| panic!("side {side}: {amount_in} sent directly failed: {e}"));
    assert_eq!(
        common::events::fills(&direct).len(),
        reading_legs,
        "side {side}: the caller changes no leg"
    );
    Reading {
        legs: reading_legs,
        tx_cu: meta.compute_units_consumed,
        caller_cu: consumed_by(&meta, &CALLER_ID),
        dropset_cu: consumed_by(&meta, &PROGRAM_ID),
        direct_cu: consumed_by(&direct, &PROGRAM_ID),
    }
}

/// The input a `swap` spends on a cold book before the leg cap stops it:
/// what fills exactly [`MAX_LEGS_PER_SWAP`] legs.
fn capped_input(side: u8) -> u64 {
    let (mut f, taker) = ten_vault_book();
    let (budget, limit) = sweep(side);
    let ata = if side == BUY {
        f.quote_ata(&taker.pubkey())
    } else {
        f.base_ata(&taker.pubkey())
    };
    let before = f.token_balance(&ata);
    let ix = f.swap_ix(&taker.pubkey(), side, budget, limit, 1);
    let meta = send_at_max_cu(&mut f, &taker, ix).expect("a whole-book swap");
    assert_eq!(
        common::events::fills(&meta).len(),
        MAX_LEGS_PER_SWAP as usize,
        "side {side}: the leg cap stops the swap"
    );
    before - f.token_balance(&ata)
}

#[test]
fn a_take_under_a_calling_program_fits_at_the_leg_cap() {
    let cap = MAX_LEGS_PER_SWAP as usize;
    for side in [BUY, SELL] {
        let one = take_under_caller(side, ONE_LEG_IN);
        let capped = take_under_caller(side, capped_input(side));
        for (r, legs) in [(&one, 1), (&capped, cap)] {
            println!(
                "side-{side} swap_exact_in by CPI over {VAULTS} cold vaults: {} legs, \
                 {} CU transaction, {} CU caller, {} CU dropset ({} CU sent directly, \
                 {} CU caller overhead)",
                r.legs,
                r.tx_cu,
                r.caller_cu,
                r.dropset_cu,
                r.direct_cu,
                r.caller_cu - r.dropset_cu,
            );
            assert_eq!(r.legs, legs, "side {side}: legs filled");
        }
        // Completing at the cap shows the heap bound holds under a caller.
        // It must also fit what clients send for a take.
        println!(
            "side-{side}: the 32 KiB default program heap holds a {cap}-leg take \
             under the caller"
        );
        assert!(
            capped.tx_cu < u64::from(SWAP_COMPUTE_UNIT_LIMIT),
            "side {side}: the capped take under the caller used {} CU, over the \
             {SWAP_COMPUTE_UNIT_LIMIT} clients send",
            capped.tx_cu
        );
    }
}

/// Everything a take on the cold book can move: the taker's two balances,
/// each vault's two legs and both treasuries.
fn book_state(f: &Fixture, taker: &Keypair) -> Vec<u64> {
    let mut s = vec![
        f.token_balance(&f.base_ata(&taker.pubkey())),
        f.token_balance(&f.quote_ata(&taker.pubkey())),
        f.token_balance(&f.base_treasury),
        f.token_balance(&f.quote_treasury),
    ];
    for i in 0..VAULTS {
        let v = f.vault(i);
        s.extend([v.base_atoms.get(), v.quote_atoms.get()]);
    }
    s
}

/// An input the book can fill, but only across more than
/// [`MAX_LEGS_PER_SWAP`] legs: one leg's worth past what fills the cap.
/// `swap_exact_in` fails with `ExactInShortFill` and moves nothing, while
/// `swap` on the same snapshot fills exactly the cap and keeps the change,
/// and a second `swap` for that change fills all of it, so the book was not
/// what ran out.
#[test]
fn a_take_past_the_leg_cap_is_a_short_fill() {
    for side in [BUY, SELL] {
        let amount = capped_input(side) + ONE_LEG_IN;
        let (mut f, taker) = ten_vault_book();
        let (_, limit) = sweep(side);
        let before = book_state(&f, &taker);
        let snapshot = f.svm.clone();

        let exact = f.swap_exact_in_ix(&taker.pubkey(), side, amount, limit);
        let err = send_at_max_cu(&mut f, &taker, exact).unwrap_err();
        assert_program_error(&err, DropsetError::ExactInShortFill);
        assert_eq!(book_state(&f, &taker), before, "side {side}: nothing moved");

        f.svm = snapshot;
        let swap = f.swap_ix(&taker.pubkey(), side, amount, limit, 1);
        let meta = send_at_max_cu(&mut f, &taker, swap).expect("swap fills to the cap");
        assert_eq!(
            common::events::fills(&meta).len(),
            MAX_LEGS_PER_SWAP as usize,
            "side {side}: swap stops at the cap"
        );
        let input = if side == BUY { 1 } else { 0 };
        let spent = before[input] - book_state(&f, &taker)[input];
        assert!(
            spent > 0 && spent < amount,
            "side {side}: swap keeps the change, spent {spent} of {amount}"
        );

        let change = amount - spent;
        let mid = book_state(&f, &taker)[input];
        f.svm.expire_blockhash();
        let rest = f.swap_ix(&taker.pubkey(), side, change, limit, 1);
        send_at_max_cu(&mut f, &taker, rest).expect("the change fills");
        assert_eq!(
            mid - book_state(&f, &taker)[input],
            change,
            "side {side}: the book fills the input past the cap"
        );
    }
}
