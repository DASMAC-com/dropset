//! Flip-in-place matching — a fill debits the consumed counter of a level
//! and credits the same level's other counter by exactly the atoms
//! inventory was credited, so the proceeds rest on the opposite side at
//! the level's `flip_price`. End-to-end against the deployed `.so` on the
//! shared [`Fixture`].

mod common;

use anchor_v2_testing::{Keypair, Signer};
use common::cold_book::{
    book_profile, send_at_max_cu, send_with_heap, ten_vault_book, vault_book, MAX_HEAP_FRAME_BYTES,
    VAULTS,
};
use common::fixture::{flip_profile, ladder_profile, simple_profile, Fixture, PROFILE_BYTES};
use dropset::{
    FillEvent, Price, Vault, LEG_KIND_FLIPPED, LEG_KIND_PRIMARY, MAX_LEGS_PER_SWAP, N_LEVELS,
};
use dropset_sdk::{SWAP_COMPUTE_UNIT_LIMIT, SWAP_HEAP_FRAME_BYTES};
use litesvm::{types::TransactionMetadata, LiteSVM};
use spl_token_2022_interface::extension::ExtensionType;

const SEED_BASE: u64 = 1_000_000;
const SEED_QUOTE: u64 = 1_085_000;
const BUY: u8 = 0;
const SELL: u8 = 1;
/// The flip spread every flipping profile here quotes, in ppm.
const SPREAD: u32 = 2_000;
const PPM: u128 = 1_000_000;

/// One ask and one bid, ±0.5% off the reference, each the whole leg.
fn two_sided() -> [u8; PROFILE_BYTES] {
    flip_profile(
        &[(5_000, 10_000, u32::MAX)],
        &[(5_000, 10_000, u32::MAX)],
        SPREAD,
    )
}

fn only_fill(meta: &TransactionMetadata) -> FillEvent {
    let fills = common::events::fills(meta);
    assert_eq!(fills.len(), 1, "expected exactly one leg");
    fills[0]
}

/// Custody holds — `treasury_residual` itself asserts each treasury covers
/// every claim — and the only unattributed slack is exact-in dust, at most
/// a couple of input atoms per taker-bound swap.
fn assert_custody(f: &Fixture, swaps: u64) {
    let (base, quote) = f.treasury_residual();
    assert!(
        base <= 2 * swaps && quote <= 2 * swaps,
        "residual ({base}, {quote}) after {swaps} swaps is more than dust"
    );
}

/// Base resting on the ask side (own asks plus flipped bids) and quote
/// resting on the bid side (own bids plus flipped asks).
fn resting(v: &Vault) -> (u64, u64) {
    let base = (0..N_LEVELS)
        .map(|i| v.remaining.asks[i].size.get() + v.remaining.bids[i].flip_size.get())
        .sum();
    let quote = (0..N_LEVELS)
        .map(|i| v.remaining.bids[i].size.get() + v.remaining.asks[i].flip_size.get())
        .sum();
    (base, quote)
}

#[test]
fn an_ask_fill_flips_and_the_round_trip_grows_the_level_by_the_spread() {
    let profile = flip_profile(&[(5_000, 10_000, u32::MAX)], &[], SPREAD);
    let mut f = Fixture::seeded_with(SEED_BASE, SEED_QUOTE, profile);
    let taker = f.funded_depositor(1_000_000, 1_000_000);

    let fill = only_fill(
        &f.swap_meta(&taker, BUY, 100_000, Price::INFINITY.as_u32(), 1)
            .expect("buy"),
    );
    let (dx, dq) = (fill.fill_base.get(), fill.fill_quote.get());
    let lvl = f.vault(0).remaining.asks[0];
    assert_eq!(
        lvl.size.get(),
        SEED_BASE - dx,
        "own side debited the output"
    );
    assert_eq!(
        lvl.flip_size.get(),
        dq,
        "flip credited the priced input leg"
    );
    assert!(lvl.flip_price.is_matchable() && lvl.flip_price < lvl.price);
    // A primary leg: it consumed `size`, reports what is left of it, and
    // carries the level's flip price so the spread reads off the event.
    assert_eq!(fill.leg_kind, LEG_KIND_PRIMARY);
    assert_eq!(fill.remaining_after.get(), lvl.size.get());
    assert_eq!(fill.flip_price, lvl.flip_price);

    // The flipped bid is the only bid on the book; a large sell takes it
    // whole, so the level is bound and no residue applies.
    let back = only_fill(
        &f.swap_meta(&taker, SELL, 1_000_000, Price::ZERO.as_u32(), 1)
            .expect("sell back"),
    );
    assert_eq!((back.sector_idx.get(), back.level_idx.get()), (0, 0));
    assert_eq!(back.fill_price, lvl.flip_price, "fills at the flip price");
    assert_eq!(back.fill_quote.get(), dq, "the whole flipped bid fills");
    let credited = lvl.flip_price.base_for_quote(dq) as u64;
    assert_eq!(back.fill_base.get(), credited);
    // A flipped leg: it consumed `flip_size`, here to zero.
    assert_eq!(back.leg_kind, LEG_KIND_FLIPPED);
    assert_eq!(back.remaining_after.get(), 0);
    assert_eq!(back.flip_price, lvl.flip_price);

    let after = f.vault(0).remaining.asks[0];
    assert_eq!(after.flip_size.get(), 0);
    // Pinned exactly: the level regains dx / (1 - r), toward zero.
    assert_eq!(after.size.get(), SEED_BASE - dx + credited);
    let ideal = (dx as u128 * PPM / (PPM - SPREAD as u128)) as u64;
    assert!(
        credited <= ideal && ideal - credited <= 2,
        "regained {credited}, ideal dx / (1 - r) = {ideal}"
    );
    assert!(after.size.get() > SEED_BASE, "grew by the captured spread");
    assert_custody(&f, 2);
}

#[test]
fn a_bid_fill_flips_and_the_round_trip_grows_the_level_by_the_spread() {
    let profile = flip_profile(&[], &[(5_000, 10_000, u32::MAX)], SPREAD);
    let mut f = Fixture::seeded_with(SEED_BASE, SEED_QUOTE, profile);
    let taker = f.funded_depositor(1_000_000, 1_000_000);

    let fill = only_fill(
        &f.swap_meta(&taker, SELL, 100_000, Price::ZERO.as_u32(), 1)
            .expect("sell"),
    );
    let (db, dq) = (fill.fill_base.get(), fill.fill_quote.get());
    let lvl = f.vault(0).remaining.bids[0];
    assert_eq!(lvl.size.get(), SEED_QUOTE - dq);
    assert_eq!(lvl.flip_size.get(), db);
    assert!(lvl.flip_price.is_matchable() && lvl.flip_price > lvl.price);
    // `remaining_after` is in the consumed side's atoms: quote on a bid.
    assert_eq!(fill.leg_kind, LEG_KIND_PRIMARY);
    assert_eq!(fill.remaining_after.get(), SEED_QUOTE - dq);
    assert_eq!(fill.flip_price, lvl.flip_price);

    let back = only_fill(
        &f.swap_meta(&taker, BUY, 1_000_000, Price::INFINITY.as_u32(), 1)
            .expect("buy back"),
    );
    assert_eq!(back.fill_price, lvl.flip_price);
    assert_eq!(back.fill_base.get(), db, "the whole flipped ask fills");
    let credited = lvl.flip_price.quote_for_base(db) as u64;
    assert_eq!(back.fill_quote.get(), credited);
    assert_eq!(back.leg_kind, LEG_KIND_FLIPPED);
    assert_eq!(back.remaining_after.get(), 0);
    assert_eq!(back.flip_price, lvl.flip_price);

    let after = f.vault(0).remaining.bids[0];
    assert_eq!(after.flip_size.get(), 0);
    // Pinned exactly: the level regains dq × (1 + r), toward zero.
    assert_eq!(after.size.get(), SEED_QUOTE - dq + credited);
    let ideal = (dq as u128 * (PPM + SPREAD as u128) / PPM) as u64;
    assert!(
        credited <= ideal && ideal - credited <= 3,
        "regained {credited}, ideal dq × (1 + r) = {ideal}"
    );
    assert!(after.size.get() > SEED_QUOTE);
    assert_custody(&f, 2);
}

#[test]
fn a_partial_fill_quotes_both_sides_of_the_level() {
    let mut f = Fixture::seeded_with(SEED_BASE, SEED_QUOTE, two_sided());
    let taker = f.funded_depositor(1_000_000, 1_000_000);
    f.swap(&taker, BUY, 100_000, Price::INFINITY.as_u32(), 1)
        .expect("partial buy");
    let ask = f.vault(0).remaining.asks[0];
    assert!(ask.size.get() > 0 && ask.flip_size.get() > 0);

    // The flipped bid (just under the ask) outranks the level's own bid
    // (0.5% under the reference), so a small sell lands on it.
    let sell = only_fill(
        &f.swap_meta(&taker, SELL, 10_000, Price::ZERO.as_u32(), 1)
            .expect("sell into the flip"),
    );
    assert_eq!(sell.level_idx.get(), 0);
    assert_eq!(sell.fill_price, ask.flip_price);
    let ask = f.vault(0).remaining.asks[0];
    assert!(ask.size.get() > 0 && ask.flip_size.get() > 0, "still both");
    // A flipped leg that leaves the counter non-zero reports what is left
    // of `flip_size`, not of `size` and not a drained zero.
    assert_eq!(sell.leg_kind, LEG_KIND_FLIPPED);
    assert_eq!(sell.remaining_after.get(), ask.flip_size.get());
    assert_eq!(sell.flip_price, ask.flip_price);

    // And the same level's own ask still fills a buy.
    let buy = only_fill(
        &f.swap_meta(&taker, BUY, 10_000, Price::INFINITY.as_u32(), 1)
            .expect("buy the own ask"),
    );
    assert_eq!(buy.level_idx.get(), 0);
    assert_eq!(buy.fill_price, ask.price);
    assert_custody(&f, 3);
}

#[test]
fn a_whipsaw_conserves_inventory_and_bounds_drainage() {
    let levels = [(5_000, 4_000, u32::MAX), (10_000, 4_000, u32::MAX)];
    let mut f = Fixture::seeded_with(
        SEED_BASE,
        SEED_QUOTE,
        flip_profile(&levels, &levels, SPREAD),
    );
    let taker = f.funded_depositor(5_000_000, 5_000_000);
    // The flush allowance per direction: 80% of each leg.
    let (base_floor, quote_floor) = (SEED_BASE / 5, SEED_QUOTE / 5);

    let mut slack: Option<(u64, u64)> = None;
    for round in 0..8 {
        let (side, limit) = if round % 2 == 0 {
            (BUY, Price::INFINITY)
        } else {
            (SELL, Price::ZERO)
        };
        f.swap(&taker, side, 300_000 + round * 1_000, limit.as_u32(), 1)
            .expect("whipsaw leg");
        let v = f.vault(0);
        let (base, quote) = (v.base_atoms.get(), v.quote_atoms.get());
        let (rest_base, rest_quote) = resting(&v);
        assert!(
            rest_base <= base && rest_quote <= quote,
            "allowance <= inventory"
        );
        // Equal atoms move on both ledgers, so the unquoted remainder of
        // each leg never moves once the flush has set it.
        let now = (base - rest_base, quote - rest_quote);
        assert_eq!(*slack.get_or_insert(now), now, "round {round}");
        assert!(base >= base_floor && quote >= quote_floor, "drainage bound");
        assert_custody(&f, round + 1);
    }
}

#[test]
fn a_flush_resets_flipped_state() {
    let mut f = Fixture::seeded_with(SEED_BASE, SEED_QUOTE, two_sided());
    let taker = f.funded_depositor(1_000_000, 1_000_000);
    f.swap(&taker, BUY, 100_000, Price::INFINITY.as_u32(), 1)
        .expect("buy");
    assert!(f.vault(0).remaining.asks[0].flip_size.get() > 0);

    let auth = f.authority.insecure_clone();
    let fresh = Price::encode(10_860_000, 0).unwrap();
    f.set_reference_price(&auth, 0, fresh.as_u32(), 1)
        .expect("re-arm the flush");
    let fill = only_fill(
        &f.swap_meta(&taker, SELL, 10_000, Price::ZERO.as_u32(), 1)
            .expect("sell after the flush"),
    );

    // The ask's flip is gone, so the sell met the level's own bid instead.
    let v = f.vault(0);
    assert_eq!(v.remaining.asks[0].flip_size.get(), 0, "flush re-centered");
    assert_eq!(fill.fill_price, v.remaining.bids[0].price);
    assert_eq!(v.remaining.bids[0].flip_size.get(), fill.fill_base.get());
}

#[test]
fn expiry_governs_both_counters() {
    let levels = [(5_000, 10_000, 60)];
    let mut f = Fixture::seeded_with(
        SEED_BASE,
        SEED_QUOTE,
        flip_profile(&levels, &levels, SPREAD),
    );
    let taker = f.funded_depositor(1_000_000, 1_000_000);
    f.swap(&taker, BUY, 100_000, Price::INFINITY.as_u32(), 1)
        .expect("buy while live");
    let before = f.vault(0).remaining.asks[0];
    assert!(before.size.get() > 0 && before.flip_size.get() > 0);

    f.warp_unix(120);
    for (side, limit) in [(SELL, Price::ZERO), (BUY, Price::INFINITY)] {
        let meta = f
            .swap_meta(&taker, side, 10_000, limit.as_u32(), 0)
            .expect("no-fill swap returns Ok");
        assert!(
            common::events::fills(&meta).is_empty(),
            "expired level filled"
        );
    }
    let after = f.vault(0).remaining.asks[0];
    assert_eq!(after.size.get(), before.size.get());
    assert_eq!(after.flip_size.get(), before.flip_size.get());
}

#[test]
fn a_zero_spread_never_flips() {
    let mut f = Fixture::seeded_with(
        SEED_BASE,
        SEED_QUOTE,
        simple_profile(5_000, 10_000, u32::MAX),
    );
    let taker = f.funded_depositor(1_000_000, 1_000_000);
    f.swap(&taker, BUY, 100_000, Price::INFINITY.as_u32(), 1)
        .expect("buy");
    // Without a flipped bid above it, the sell meets the level's own bid.
    let sell = only_fill(
        &f.swap_meta(&taker, SELL, 10_000, Price::ZERO.as_u32(), 1)
            .expect("sell"),
    );
    let v = f.vault(0);
    assert_eq!(sell.fill_price, v.remaining.bids[0].price);
    for p in v.remaining.asks.iter().chain(v.remaining.bids.iter()) {
        assert_eq!(p.flip_price, Price::ZERO, "zero spread writes the sentinel");
        assert_eq!(p.flip_size.get(), 0, "zero spread never credits a flip");
    }
    assert_eq!(sell.flip_price, Price::ZERO, "the event reports no flip");
}

#[test]
fn a_full_spread_flushes_to_no_flip_and_reports_zero() {
    // A 100% spread puts the ask's flip bid at zero, so the flush stores
    // the `Price::ZERO` sentinel rather than a price, even though the
    // spread itself is non-zero. The level never flips, and the event
    // carries that zero through.
    let profile = flip_profile(&[(5_000, 10_000, u32::MAX)], &[], 1_000_000);
    let mut f = Fixture::seeded_with(SEED_BASE, SEED_QUOTE, profile);
    let taker = f.funded_depositor(1_000_000, 1_000_000);
    let fill = only_fill(
        &f.swap_meta(&taker, BUY, 100_000, Price::INFINITY.as_u32(), 1)
            .expect("buy"),
    );
    let lvl = f.vault(0).remaining.asks[0];
    assert!(!lvl.flip_price.is_matchable(), "the flip cannot be matched");
    assert_eq!(lvl.flip_size.get(), 0, "so nothing was credited");
    assert_eq!(fill.leg_kind, LEG_KIND_PRIMARY);
    assert_eq!(fill.flip_price, Price::ZERO, "the event reports no flip");
}

#[test]
fn a_soft_revert_restores_both_counters() {
    let mut f = Fixture::seeded_with(SEED_BASE, SEED_QUOTE, two_sided());
    let taker = f.funded_depositor(1_000_000, 1_000_000);
    f.swap(&taker, BUY, 100_000, Price::INFINITY.as_u32(), 1)
        .expect("buy");
    let before = f.vault(0);

    // One revert consuming the flip (credits `size`), one consuming the
    // own ask (credits `flip_size`): each must restore both counters.
    for (side, limit) in [(SELL, Price::ZERO), (BUY, Price::INFINITY)] {
        f.swap(&taker, side, 50_000, limit.as_u32(), u64::MAX)
            .expect("soft revert");
        let after = f.vault(0);
        for i in 0..N_LEVELS {
            for (a, b) in [
                (after.remaining.asks[i], before.remaining.asks[i]),
                (after.remaining.bids[i], before.remaining.bids[i]),
            ] {
                assert_eq!(a.size.get(), b.size.get(), "size restored");
                assert_eq!(a.flip_size.get(), b.flip_size.get(), "flip restored");
            }
        }
        assert_eq!(after.base_atoms.get(), before.base_atoms.get());
        assert_eq!(after.quote_atoms.get(), before.quote_atoms.get());
    }
}

// ── The full-flip compute measurement ────────────────────────────────

/// What a one-atom sell into a cold ten-vault book cost before guard 1f
/// ended the walk: every one of the book's entries visited, ~2.4k CU
/// each, for zero fills. A dust walk must now come in under half of it; it
/// measures 86.4k CU, the same as flushing all ten vaults with no fill. The
/// one-atom Buy is held to the same bound.
const OLD_DUST_WALK_CU: u64 = 247_000;

/// A one-atom sell above price 1 buys one quote atom at the best bid and
/// pays zero base for it, so guard 1f fires — and since the taker's own
/// budget is the binding cap, the walk ends there rather than skipping on
/// down every lower bid.
#[test]
fn a_one_atom_sell_ends_the_walk() {
    let (mut f, taker) = ten_vault_book();
    let base_ata = f.base_ata(&taker.pubkey());
    let before = f.token_balance(&base_ata);

    let sell = f.swap_ix(&taker.pubkey(), SELL, 1, Price::ZERO.as_u32(), 0);
    let meta = send_at_max_cu(&mut f, &taker, sell).expect("dust sell");

    assert!(common::events::fills(&meta).is_empty(), "nothing fills");
    assert_eq!(f.token_balance(&base_ata), before, "the atom stays put");
    let cu = meta.compute_units_consumed;
    println!("one-atom sell over {VAULTS} cold vaults: {cu} CU");
    assert!(
        cu < OLD_DUST_WALK_CU / 2,
        "a dust sell must not walk the book: {cu} CU"
    );
}

/// A whole-book take on a fully flipped ten-vault book stops at the leg cap.
///
/// Every bid level of every vault is sold into first, so each has flipped
/// to a resting ask: a Buy then collects one own and one flipped entry per
/// level, `2 × N_LEVELS × VAULTS`, the most a single take can see at the
/// default vault cap — and so the largest matching heap, and the largest
/// up-front leg reservations, the 32 KiB bump heap has to hold. The sells
/// go one level at a time (a limit at that level's price), ten legs each.
///
/// The Buy that follows can afford every entry, so only
/// [`MAX_LEGS_PER_SWAP`] stops it: it must complete with exactly that many
/// legs and leave the rest of its budget with the taker. It declares the
/// market's maximum platform fee, so the heap also holds the fee's ATA
/// create, its transfer and its `PlatformFeeEvent` after the capped legs —
/// the most a take allocates. Before the cap the same take aborted on the
/// heap at its seventeenth leg. The emission now writes each event on the
/// stack, so the heap no longer sizes the cap; compute does (see
/// `MAX_LEGS_PER_SWAP`).
///
/// First the same take soft-reverts at the cap (a `min_out` no fill can
/// meet): it must restore every leg it touched and transfer nothing.
#[test]
fn a_whole_book_take_on_a_fully_flipped_book_stops_at_the_leg_cap() {
    let (mut f, taker) = ten_vault_book();
    let flush_cu = flip_every_bid(&mut f, &taker, VAULTS);
    let entries = buy_prices(&f).len();

    let quote_ata = f.quote_ata(&taker.pubkey());
    let budget = f.token_balance(&quote_ata);
    let vaults_before: Vec<Vault> = (0..VAULTS).map(|i| f.vault(i)).collect();
    let revert = f.swap_ix(
        &taker.pubkey(),
        BUY,
        budget,
        Price::INFINITY.as_u32(),
        u64::MAX,
    );
    let meta = send_at_max_cu(&mut f, &taker, revert).expect("a soft-revert at the cap");
    assert!(
        common::events::fills(&meta).is_empty(),
        "a soft-revert emits nothing"
    );
    assert_eq!(f.token_balance(&quote_ata), budget, "nothing is spent");
    for (i, before) in (0..VAULTS).zip(&vaults_before) {
        let after = f.vault(i);
        assert_eq!(
            (
                after.base_atoms.get(),
                after.quote_atoms.get(),
                resting(&after)
            ),
            (
                before.base_atoms.get(),
                before.quote_atoms.get(),
                resting(before)
            ),
            "vault {i} is restored"
        );
    }

    let meta = fee_bearing_take(&mut f, &taker, BUY, None).expect("a whole-book take completes");
    let legs = common::events::fills(&meta).len();
    let cu = meta.compute_units_consumed;
    let spent = budget - f.token_balance(&quote_ata);
    println!(
        "full-flip take over {VAULTS} vaults: {entries} entries collected, {legs} legs \
         filled in {cu} CU, {spent} of {budget} quote spent. Flushing all {VAULTS} vaults \
         with no fill: {flush_cu} CU"
    );
    assert_eq!(
        legs, MAX_LEGS_PER_SWAP as usize,
        "the take stops at the cap"
    );
    assert!(
        spent < budget,
        "the budget past the cap stays with the taker"
    );
    assert!(
        cu < FULL_FLIP_TAKE_CU,
        "the full-flip take used {cu} CU, over its {FULL_FLIP_TAKE_CU} ceiling"
    );
    assert_custody(&f, N_LEVELS as u64 + 1);
}

/// Ceiling on the fee-bearing full-flip take at the leg cap. It measures
/// 231.8k CU; the ceiling keeps about two legs (~9k CU each) of slack.
const FULL_FLIP_TAKE_CU: u64 = 250_000;

/// Floor on the legs a cold take completes within what a bare `swap` gets
/// with no budget instruction, for a caller that sends none; the taker bot
/// and the TUI send [`SWAP_COMPUTE_UNIT_LIMIT`]. Only a take that clears
/// most of the book runs past it.
/// Eleven fit on either side as measured, the twelfth crossing 200k; the
/// floor keeps one leg (~9k CU) of slack for program changes. The reading is
/// the least the swap's four ATA searches can cost, because
/// [`ten_vault_book`] grinds its keys: when fixture keys were random, those
/// searches swung a cold take by 11k CU or more between runs, and the floor
/// drew two legs fewer on a bad one.
const DEFAULT_BUDGET_LEGS: usize = 10;

/// Ceiling on a cold take that strands one atom one leg short of the cap,
/// where the atom, not the cap, must end the walk. It measures 205.9k CU
/// on either side; were the atom to walk the rest of the book
/// instead, the 60-odd entries a side has left would add ~2.4k CU each,
/// well past this.
const STRANDED_TAKE_CU: u64 = 300_000;

/// The costliest cold take: a take on a cold ten-vault book (every vault flushed
/// in the same transaction) sized leg by leg up to [`MAX_LEGS_PER_SWAP`], on
/// each side, with and without one atom stranded past its last leg, then
/// once with a budget for the whole book. The deepest of them needs the
/// [`SWAP_COMPUTE_UNIT_LIMIT`] clients send; the first
/// [`DEFAULT_BUDGET_LEGS`] legs must fit what a bare `swap` gets. A take
/// stranding one atom a leg short of the cap must complete without walking
/// the book, and the whole-book take stops at the cap rather than faulting
/// past it.
#[test]
fn a_cold_take_at_the_leg_cap_fits_the_swap_compute_budget() {
    let cap = MAX_LEGS_PER_SWAP as usize;
    for side in [SELL, BUY] {
        let ColdCeiling {
            legs,
            cu,
            legs_in_default,
            stranded,
            whole_book,
        } = cold_take_to_the_leg_cap(side);
        println!(
            "cold side-{side} take to the leg cap over {VAULTS} vaults: {legs} legs, \
             costliest {cu} CU, {legs_in_default} legs within the default budget, \
             stranding one atom {stranded:?}, whole-book budget {whole_book:?} (legs, CU)"
        );
        assert_eq!(legs, cap, "side {side}: legs a take completes");
        let (stranded_legs, stranded_cu) = stranded;
        assert_eq!(
            stranded_legs,
            cap - 1,
            "side {side}: a take stranding one atom past {} legs should complete them",
            cap - 1
        );
        assert!(
            stranded_cu < STRANDED_TAKE_CU,
            "side {side}: the take stranding one atom used {stranded_cu} CU, over the \
             {STRANDED_TAKE_CU} it fits without walking the book"
        );
        assert_eq!(
            whole_book.0, cap,
            "side {side}: a whole-book budget stops at the cap"
        );
        assert!(
            cu < u64::from(SWAP_COMPUTE_UNIT_LIMIT),
            "side {side}: the costliest cold take used {cu} CU, over the \
             {SWAP_COMPUTE_UNIT_LIMIT} clients send"
        );
        assert!(
            legs_in_default >= DEFAULT_BUDGET_LEGS,
            "side {side}: only {legs_in_default} legs fit the {} a bare swap gets",
            common::DEFAULT_INSTRUCTION_CU
        );
    }
}

/// Size `side` takes on fresh cold books one leg at a time, from one full
/// tie group up to the leg cap, then take the whole book.
///
/// Legs move ten at a time across the identical vaults when sized by limit
/// price, so the sizes are built from input atoms instead: what each tie
/// group consumes, read off a primed twin (the build is deterministic, and
/// priming the measured book would warm it), whole groups summed and the
/// last split into per-leg steps. Each size also runs one atom over, the
/// remainder a level-capped leg can leave behind.
fn cold_take_to_the_leg_cap(side: u8) -> ColdCeiling {
    let (dust_limit, budget) = if side == SELL {
        (Price::ZERO.as_u32(), 20_000_000)
    } else {
        (Price::INFINITY.as_u32(), 50_000_000)
    };
    let cap = MAX_LEGS_PER_SWAP as usize;
    let per_group = VAULTS as usize;
    let groups = cap / per_group + 1;
    assert!(
        groups <= N_LEVELS,
        "the cap reaches past one side of the book"
    );
    let (mut twin, primer) = ten_vault_book();
    let prime = twin.swap_ix(&primer.pubkey(), side, 1, dust_limit, u64::MAX);
    send_at_max_cu(&mut twin, &primer, prime).expect("priming revert");
    let levels: Vec<u32> = {
        let v = twin.vault(0);
        let book = if side == SELL {
            &v.remaining.bids
        } else {
            &v.remaining.asks
        };
        book[..groups].iter().map(|l| l.price.as_u32()).collect()
    };
    let ata = if side == SELL {
        twin.base_ata(&primer.pubkey())
    } else {
        twin.quote_ata(&primer.pubkey())
    };
    let mut consumed = Vec::new();
    for limit in levels {
        let before = twin.token_balance(&ata);
        twin.svm.expire_blockhash();
        let take = twin.swap_ix(&primer.pubkey(), side, budget, limit, 1);
        let meta = send_at_max_cu(&mut twin, &primer, take).expect("one tie group");
        assert_eq!(common::events::fills(&meta).len(), per_group);
        consumed.push(before - twin.token_balance(&ata));
    }

    let take = |amount: u64| -> (usize, u64) {
        let (mut f, taker) = ten_vault_book();
        let ix = f.swap_ix(&taker.pubkey(), side, amount, dust_limit, 1);
        let meta = send_at_max_cu(&mut f, &taker, ix)
            .unwrap_or_else(|e| panic!("side {side}: a take of {amount} failed: {e}"));
        (
            common::events::fills(&meta).len(),
            meta.compute_units_consumed,
        )
    };
    let mut ceiling = ColdCeiling::default();
    for legs in per_group..=cap {
        let (group, extra) = (legs / per_group, legs % per_group);
        let whole: u64 = consumed[..group].iter().sum();
        let amount = whole + extra as u64 * (consumed[group] / per_group as u64);
        for remainder in [0, 1] {
            let (filled, used) = take(amount + remainder);
            ceiling.legs = ceiling.legs.max(filled);
            ceiling.cu = ceiling.cu.max(used);
            if used < common::DEFAULT_INSTRUCTION_CU {
                ceiling.legs_in_default = ceiling.legs_in_default.max(filled);
            }
            // Recorded one leg short of the cap: at the cap itself the cap
            // ends the walk whatever the stranded atom does, so only below
            // it can the measurement catch an atom that walks the book.
            if remainder == 1 && legs == cap - 1 {
                ceiling.stranded = (filled, used);
            }
        }
    }
    ceiling.whole_book = take(budget);
    ceiling.cu = ceiling.cu.max(ceiling.whole_book.1);
    ceiling
}

/// Seed for a dust-quoting vault: at 12% of a leg a level, each of its asks
/// rests ~770 base atoms, a `Fill` leg worth a few thousand quote atoms.
const DUST_BASE: u64 = 6_400;
const DUST_QUOTE: u64 = 64_000;

/// One dust-quoting vault priced ahead of every honest level puts its eight
/// asks at the front of every Buy's walk, fewer than the leg cap, so the take
/// walks through them into the honest vault and settles, the honest vault
/// supplying the fill.
#[test]
fn an_honest_take_walks_past_one_dust_vaults_asks() {
    let (f, fills) = dust_prefix_take(1);
    let base_from = |honest: bool| -> u64 {
        fills
            .iter()
            .filter(|e| (e.sector_idx.get() == 0) == honest)
            .map(|e| e.fill_base.get())
            .sum()
    };
    let dust_legs = fills.iter().filter(|e| e.sector_idx.get() != 0).count();
    println!(
        "take past one dust vault: {} legs, {dust_legs} of them dust, {} base from \
         the dust and {} from the honest vault",
        fills.len(),
        base_from(false),
        base_from(true)
    );
    assert_eq!(dust_legs, N_LEVELS, "every dust ask fills first");
    assert!(fills.len() > dust_legs, "the take reaches the honest vault");
    assert!(
        base_from(true) > 10 * base_from(false),
        "the honest vault, not the dust, supplies the fill"
    );
    assert_custody(&f, 1);
}

/// The cap's known limit, pinned: sixteen dust entries ahead of the book,
/// the count one vault reaches alone once its bids flip (eight own asks plus
/// eight flipped bids) and two vaults' asks reach here, outnumber the
/// [`MAX_LEGS_PER_SWAP`] legs a take fills. The take fills the cap with dust
/// and settles without reaching the honest vault: it never aborts and the
/// taker keeps the rest of the budget, but gets no useful fill. A cap of
/// seventeen or more walks past them; see `MAX_LEGS_PER_SWAP`.
#[test]
fn a_sixteen_entry_dust_prefix_fills_the_cap_with_dust() {
    let (f, fills) = dust_prefix_take(2);
    let dust_legs = fills.iter().filter(|e| e.sector_idx.get() != 0).count();
    println!(
        "take into a sixteen-entry dust prefix: {} legs, {dust_legs} of them dust",
        fills.len()
    );
    assert_eq!(
        fills.len(),
        MAX_LEGS_PER_SWAP as usize,
        "the take stops at the cap"
    );
    assert_eq!(dust_legs, fills.len(), "every leg is dust");
    assert_custody(&f, 1);
}

/// An honest vault at sector 0 and `hostile` dust-quoting vaults priced
/// from a reference ~8% below it, so all their asks sort first, then a Buy
/// with a real budget: the fixture and the take's fills.
fn dust_prefix_take(hostile: usize) -> (Fixture, Vec<FillEvent>) {
    let ladder: Vec<(u32, u16, u32)> = (0..N_LEVELS as u32)
        .map(|i| ((i + 1) * 1_000, 1_200, u32::MAX))
        .collect();
    let profile = ladder_profile(&ladder, &ladder);
    let mut f = Fixture::bootstrap();
    let auth = f.authority.insecure_clone();
    let honest = Price::encode(10_850_000, 0).unwrap().as_u32();
    let dust = Price::encode(10_000_000, 0).unwrap().as_u32();
    let vaults = core::iter::once((honest, SEED_BASE, SEED_QUOTE))
        .chain(core::iter::repeat_n((dust, DUST_BASE, DUST_QUOTE), hostile));
    for (i, (reference, base, quote)) in (0u32..).zip(vaults) {
        let leader = f.funded_keypair(10 * common::SIGNER_FUNDING_LAMPORTS);
        f.create_vault(0, auth.pubkey(), false, leader.pubkey())
            .expect("vault");
        f.set_reference_price(&auth, i, reference, 0).expect("ref");
        f.set_liquidity_profile(&auth, i, profile).expect("profile");
        f.deposit_leader_as(&leader, i, base, quote, base, quote)
            .expect("seed");
        f.svm.expire_blockhash();
    }
    let taker = f.funded_depositor(20_000_000, 50_000_000);
    let buy = f.swap_ix(&taker.pubkey(), BUY, 5_000_000, Price::INFINITY.as_u32(), 1);
    let meta = send_at_max_cu(&mut f, &taker, buy).expect("the take settles");
    let fills = common::events::fills(&meta);
    (f, fills)
}

/// Build a fully flipped `vaults`-vault book on `fixture` and take it with
/// the whole-balance Buy, declaring the platform fee when `with_fee` and
/// behind `heap_bytes` when given: the take's legs and CU, or the error it
/// failed with.
fn take_a_flipped_book(
    fixture: Fixture,
    vaults: u32,
    with_fee: bool,
    heap_bytes: Option<u32>,
) -> Result<(usize, u64), String> {
    let (mut f, taker) = vault_book(fixture, vaults);
    flip_every_bid(&mut f, &taker, vaults);
    whole_balance_take(&mut f, &taker, BUY, with_fee, heap_bytes).map(|meta| {
        (
            common::events::fills(&meta).len(),
            meta.compute_units_consumed,
        )
    })
}

/// The fee-bearing take at the leg cap fits the default 32 KiB heap on the
/// deepest flipped book a test can build, [`HEAP_PROBE_MAX_VAULTS`]. The
/// emission writes each event on the stack, so the heap no longer bounds the
/// cap; compute does (see `MAX_LEGS_PER_SWAP`). `make program-heap-probe`
/// reports where the heap stands.
#[test]
fn the_take_at_the_leg_cap_fits_the_default_heap() {
    let vaults = HEAP_PROBE_MAX_VAULTS;
    let (legs, cu) = take_a_flipped_book(Fixture::bootstrap_first_bump(), vaults, true, None)
        .unwrap_or_else(|e| panic!("the fee-bearing take on {vaults} vaults faulted: {e}"));
    println!("fee-bearing take at the cap over {vaults} flipped vaults: {legs} legs, {cu} CU");
    assert_eq!(
        legs, MAX_LEGS_PER_SWAP as usize,
        "the take stops at the cap"
    );
}

/// The fee-bearing take at the cap on a Token-2022 quote leg, whose
/// `transfer_checked` and fee-ATA create run under the other token program,
/// completes on the default heap like the SPL-token one, under
/// [`TOKEN_2022_TAKE_CU`].
#[test]
fn a_take_at_the_leg_cap_completes_on_a_token_2022_leg() {
    let fixture = Fixture::bootstrap_with_quote(common::TOKEN_2022_PROGRAM_ID, |svm, auth| {
        common::create_token2022_mint(svm, auth)
    });
    let (legs, cu) = take_a_flipped_book(fixture, VAULTS, true, None)
        .unwrap_or_else(|e| panic!("the Token-2022 take at the cap faulted: {e}"));
    println!("fee-bearing take at the cap on a Token-2022 quote leg: {legs} legs, {cu} CU");
    assert_eq!(
        legs, MAX_LEGS_PER_SWAP as usize,
        "the take stops at the cap"
    );
    assert!(
        cu < TOKEN_2022_TAKE_CU,
        "the Token-2022 take used {cu} CU, over its {TOKEN_2022_TAKE_CU} ceiling"
    );
}

/// Ceiling on the Token-2022 take at the cap. It measures 241.2k CU; its
/// taker and mints are not ground to first-bump ATAs (the grind knows only
/// SPL-token legs), so the reading is fixed by the test's keys rather than
/// the least its searches can cost. The ceiling keeps about two legs of
/// slack.
const TOKEN_2022_TAKE_CU: u64 = 260_000;

/// Vaults on the book, none flipped, whose take outgrows the default heap: the
/// book reserves ~640 B a vault, so the reservation alone passes 32 KiB short
/// of this count.
const HEAP_BOUND_VAULTS: u32 = 60;

/// A `RequestHeapFrame` raises the program's heap bound. The installed
/// allocator (Pinocchio's `default_allocator!`, which Anchor v2 installs)
/// ends at the 256 KiB maximum frame rather than the 32 KiB default, so an
/// allocation past the default frame faults only because the VM has not
/// mapped it, and a frame request maps it. The fee-bearing take on a
/// [`HEAP_BOUND_VAULTS`]-vault book faults at the default frame's end; behind
/// a 256 KiB request the same take completes.
#[test]
fn a_heap_frame_request_raises_the_heap_bound() {
    let take = |heap_bytes: Option<u32>| {
        let (mut f, taker) = vault_book(Fixture::bootstrap_first_bump(), HEAP_BOUND_VAULTS);
        whole_balance_take(&mut f, &taker, BUY, true, heap_bytes)
    };
    let err = take(None).expect_err("the take on the deep book outgrows the default heap");
    // The heap region is the VM's `MM_HEAP_START`, 0x3_0000_0000.
    assert!(
        err.contains("Access violation") && err.contains("at address 0x3000"),
        "a heap fault, not {err}"
    );
    let meta = take(Some(MAX_HEAP_FRAME_BYTES))
        .unwrap_or_else(|e| panic!("the take behind a 256 KiB frame faulted: {e}"));
    let legs = common::events::fills(&meta).len();
    println!(
        "fee-bearing take on {HEAP_BOUND_VAULTS} vaults behind a 256 KiB heap frame: {legs} \
         legs, {} CU",
        meta.compute_units_consumed
    );
    assert_eq!(
        legs, MAX_LEGS_PER_SWAP as usize,
        "the take stops at the cap"
    );
}

/// Vault counts the heap probe measures past ten: a book's ~640 B
/// reservation per vault spreads them, so a build's peak shows at one count
/// or another whichever side of the default heap it falls.
const HEAP_PROBE_VAULTS: [u32; 2] = [VAULTS + 1, HEAP_PROBE_MAX_VAULTS];

/// The most vaults the heap probe builds a book over: [`flip_every_bid`]
/// flips a level with one sell taking a leg a vault, which the leg cap
/// stops past [`MAX_LEGS_PER_SWAP`] vaults.
const HEAP_PROBE_MAX_VAULTS: u32 = MAX_LEGS_PER_SWAP;

/// The fee-bearing take at the leg cap's heap use, two ways. First, the
/// most vaults it completes on with the default 32 KiB heap. Then its
/// high-water to the KiB at each of [`HEAP_PROBE_VAULTS`]: the smallest
/// `RequestHeapFrame` it completes behind, found by bisection over the 1 KiB
/// steps a frame request takes. The allocator ends at the 256 KiB maximum,
/// so a take faults only past the mapped frame, and the least frame that
/// holds it bounds its peak from above by under 1 KiB. A count whose take
/// fits the default heap prints that instead. A measurement, not a pin:
/// `make program-heap-probe` runs it to compare two builds.
#[test]
#[ignore = "a measurement; run by `make program-heap-probe`"]
fn heap_high_water_of_the_take_at_the_leg_cap() {
    const KIB: u32 = 1024;
    let take = |vaults: u32, kib: Option<u32>| {
        take_a_flipped_book(
            Fixture::bootstrap_first_bump(),
            vaults,
            true,
            kib.map(|k| k * KIB),
        )
    };
    let most = (VAULTS..=HEAP_PROBE_MAX_VAULTS)
        .take_while(|&vaults| take(vaults, None).is_ok())
        .last();
    println!("heap probe: most vaults on the default heap: {most:?}");
    for vaults in HEAP_PROBE_VAULTS {
        let (mut low, mut high) = (32, MAX_HEAP_FRAME_BYTES / KIB);
        let (legs, cu) = take(vaults, Some(high))
            .unwrap_or_else(|e| panic!("{vaults} vaults fault at 256 KiB: {e}"));
        if take(vaults, Some(low)).is_ok() {
            println!("heap probe: {vaults} vaults: {legs} legs, {cu} CU, fits 32 KiB");
            continue;
        }
        while high - low > 1 {
            let mid = low.midpoint(high);
            if take(vaults, Some(mid)).is_ok() {
                high = mid;
            } else {
                low = mid;
            }
        }
        println!(
            "heap probe: {vaults} vaults: {legs} legs, {cu} CU, peak heap in \
             ({low}, {high}] KiB"
        );
    }
}

/// Ceiling on a Sell behind eight hostile vaults ([`hostile_take`]). It
/// measures 487.1k CU: 128 skipped dust
/// entries and 13 filled legs with the platform fee, on a book every vault
/// of which has already flushed (a flush would reset the flipped entries).
const WORST_TAKE_CU: u64 = 510_000;

/// Ceiling on [`own_side_dust_take`], which measures 348.6k CU on a Sell: ten
/// vaults flushed, 72 dust bids skipped and eight legs filled.
const OWN_SIDE_DUST_TAKE_CU: u64 = 365_000;

/// The Sell behind eight hostile vaults, under the limit clients send ahead of
/// a bare `swap`. It is not the costliest shape: nine hostile vaults ahead of
/// one honest one skip 144 entries and fill as many legs for more
/// ([`the_nine_hostile_vault_take_fits_the_swap_compute_budget`]).
#[test]
fn the_worst_take_fits_the_swap_compute_budget() {
    let DustTake {
        legs,
        honest,
        dust_resting,
        cu,
    } = hostile_take(SELL, 8, true, None);
    println!(
        "worst take: {dust_resting} dust entries skipped, {legs} legs filled with the fee, \
         {cu} CU"
    );
    assert_eq!(
        dust_resting,
        2 * N_LEVELS * 8,
        "both bid-side counters of every hostile level rest as dust"
    );
    assert_eq!(
        legs, MAX_LEGS_PER_SWAP as usize,
        "the take stops at the cap"
    );
    assert_eq!(honest, legs, "every dust entry is skipped, none filled");
    assert!(
        cu < WORST_TAKE_CU && cu < u64::from(SWAP_COMPUTE_UNIT_LIMIT),
        "the worst take used {cu} CU, over its {WORST_TAKE_CU} ceiling or the \
         {SWAP_COMPUTE_UNIT_LIMIT} clients send"
    );
}

/// The eight-hostile Sell sent the way the Rust clients send a swap, behind the
/// SDK's [`SWAP_HEAP_FRAME_BYTES`] frame, whose heap cost every program
/// invocation in the take pays, CPIs included. It must still fit the
/// [`SWAP_COMPUTE_UNIT_LIMIT`] sent beside it.
#[test]
fn the_worst_take_behind_the_client_heap_frame_fits_the_limit() {
    let DustTake { legs, cu, .. } = hostile_take(SELL, 8, true, Some(SWAP_HEAP_FRAME_BYTES));
    println!("worst take behind the client heap frame: {legs} legs, {cu} CU");
    assert_eq!(
        legs, MAX_LEGS_PER_SWAP as usize,
        "the take stops at the cap"
    );
    assert!(
        cu < WORST_TAKE_CU && cu < u64::from(SWAP_COMPUTE_UNIT_LIMIT),
        "the framed worst take used {cu} CU, over its {WORST_TAKE_CU} ceiling or the \
         {SWAP_COMPUTE_UNIT_LIMIT} clients send"
    );
}

/// The nine-hostile-vault shape
/// [`the_worst_take_fits_the_swap_compute_budget`] names, measured bare
/// and behind the client heap frame: as many legs as the eight-hostile take
/// and 16 more skips. Each reading stays under [`NINE_HOSTILE_TAKE_CU`] and the
/// [`SWAP_COMPUTE_UNIT_LIMIT`] clients send.
#[test]
fn the_nine_hostile_vault_take_fits_the_swap_compute_budget() {
    for heap_bytes in [None, Some(SWAP_HEAP_FRAME_BYTES)] {
        let DustTake {
            legs,
            honest,
            dust_resting,
            cu,
        } = hostile_take(SELL, 9, true, heap_bytes);
        println!(
            "nine-hostile take, heap frame {heap_bytes:?}: {dust_resting} dust entries \
             skipped, {legs} legs filled with the fee, {cu} CU"
        );
        assert_eq!(dust_resting, 2 * N_LEVELS * 9, "every hostile entry rests");
        assert_eq!(
            legs,
            (2 * N_LEVELS).min(MAX_LEGS_PER_SWAP as usize),
            "the honest vault's entries fill to the cap"
        );
        assert_eq!(honest, legs, "every dust entry is skipped, none filled");
        assert!(
            cu < NINE_HOSTILE_TAKE_CU && cu < u64::from(SWAP_COMPUTE_UNIT_LIMIT),
            "the nine-hostile take used {cu} CU, over its {NINE_HOSTILE_TAKE_CU} ceiling \
             or the {SWAP_COMPUTE_UNIT_LIMIT} clients send"
        );
    }
}

/// Ceiling on the nine-hostile Sell ([`hostile_take`]), which measures 519.0k CU bare
/// and 520.4k behind the client heap frame, the costliest SPL-token Sell.
const NINE_HOSTILE_TAKE_CU: u64 = 525_000;

/// Both dust shapes, sold behind the client heap frame on each Token-2022 leg
/// shape a Sell mirrors (every [`Token2022Legs`] but `BaseWithFee`), each under [`TOKEN_2022_DUST_TAKE_CU`] and
/// the [`SWAP_COMPUTE_UNIT_LIMIT`] clients send. Every reading prints
/// before any is asserted.
#[test]
fn the_dust_takes_on_token_2022_legs_fit_the_limit() {
    let mut readings = Vec::new();
    for legs in [
        Token2022Legs::Quote,
        Token2022Legs::QuoteWithFee,
        Token2022Legs::Base,
        Token2022Legs::Both,
    ] {
        for hostile in [8, 9] {
            let take = token_2022_dust_take(SELL, hostile, legs, true);
            println!(
                "Token-2022 dust take, {legs:?} legs, {hostile} hostile vaults, behind the \
                 client heap frame: {} dust entries skipped, {} legs filled with the fee, {} CU",
                take.dust_resting, take.legs, take.cu
            );
            readings.push((legs, hostile, take));
        }
    }
    for (
        shape,
        hostile,
        DustTake {
            legs,
            dust_resting,
            cu,
            ..
        },
    ) in readings
    {
        assert_eq!(dust_resting, 2 * N_LEVELS * hostile as usize);
        let honest_entries = 2 * N_LEVELS * (VAULTS - hostile) as usize;
        assert_eq!(legs, honest_entries.min(MAX_LEGS_PER_SWAP as usize));
        assert!(
            cu < TOKEN_2022_DUST_TAKE_CU && cu < u64::from(SWAP_COMPUTE_UNIT_LIMIT),
            "the {shape:?} Token-2022 take on {hostile} hostile vaults used {cu} CU, over \
             its {TOKEN_2022_DUST_TAKE_CU} ceiling or the {SWAP_COMPUTE_UNIT_LIMIT} clients \
             send"
        );
    }
}

/// Ceiling on a Sell's [`token_2022_dust_take`]. Its costliest reading is the nine-hostile
/// take on a fee-bearing quote leg, 543.8k CU, 6.2k under
/// [`SWAP_COMPUTE_UNIT_LIMIT`], the reading `MAX_LEGS_PER_SWAP` is sized to; the
/// others run 495.2k to 537.3k. So the limit, not slack, sets this ceiling. The
/// keys are not ground, so a reading carries whatever rejected ATA bumps they draw
/// at 1,500 CU each: the plain quote-leg take on eight hostile vaults read 513.8k
/// on another key draw, before rc.4. No transfer hook can add to it, whenever its
/// program is set: the leg CPIs pass `transfer_checked` its four accounts and no
/// hook's extra accounts, so Token-2022 refuses a hooked transfer
/// (`token_2022_extensions.rs`).
const TOKEN_2022_DUST_TAKE_CU: u64 = 549_000;

/// Nine hostile vaults' dust on the side a Sell walks costs the take a
/// skip each, and the take still settles against the honest vault.
#[test]
fn an_own_side_dust_take_fits_the_swap_compute_budget() {
    let DustTake {
        legs,
        honest,
        dust_resting,
        cu,
    } = own_side_dust_take(SELL);
    println!(
        "own-side dust take: {dust_resting} dust bids skipped, {legs} honest legs filled, \
         {cu} CU"
    );
    assert_eq!(
        dust_resting,
        N_LEVELS * 9,
        "every hostile bid rests as dust"
    );
    assert_eq!(legs, N_LEVELS, "every honest bid fills");
    assert_eq!(honest, legs, "every dust bid is skipped, none filled");
    assert!(
        cu < OWN_SIDE_DUST_TAKE_CU && cu < u64::from(SWAP_COMPUTE_UNIT_LIMIT),
        "the own-side dust take used {cu} CU, over its {OWN_SIDE_DUST_TAKE_CU} ceiling \
         or the {SWAP_COMPUTE_UNIT_LIMIT} clients send"
    );
}

/// Ceiling on the Buy [`own_side_dust_take`], which measures 366.0k CU.
const OWN_SIDE_DUST_BUY_CU: u64 = 380_000;

/// Ceiling on the SPL-token Buy dust takes: 516.7k and 519.5k CU behind eight
/// hostile vaults, 561.4k and 559.8k behind nine, bare and framed. The framed
/// one reads less only because the two draw different keys, whose rejected
/// bumps cost 1,500 CU each.
const BUY_DUST_TAKE_CU: u64 = 570_000;

/// Ceiling on the Token-2022 Buy dust takes, on keys not ground to first-bump
/// ATAs: 529.6k to 538.0k CU behind eight hostile vaults, 561.7k to 577.2k
/// behind nine, the most on a fee-bearing base leg.
const TOKEN_2022_BUY_DUST_TAKE_CU: u64 = 580_000;

/// The Buy mirrors of the eight- and nine-hostile SPL-token takes, bare and
/// behind the client heap frame: hostile asks and flipped bids below price 1,
/// ahead of the honest vaults'. Every reading prints before any is asserted.
#[test]
fn nine_hostile_vaults_push_a_buy_over_the_limit() {
    let mut readings = Vec::new();
    for heap_bytes in [None, Some(SWAP_HEAP_FRAME_BYTES)] {
        for hostile in [8, 9] {
            let take = hostile_take(BUY, hostile, true, heap_bytes);
            println!(
                "buy-side dust take, {hostile} hostile vaults, heap frame {heap_bytes:?}: {take:?}"
            );
            readings.push((format!("frame {heap_bytes:?}"), hostile, take));
        }
    }
    assert_buy_dust_takes(readings, BUY_DUST_TAKE_CU);
}

/// The Buy mirrors of the Token-2022 dust takes, behind the client heap
/// frame. The fee-bearing leg is the base one, which a Buy is paid in.
#[test]
fn nine_hostile_vaults_push_a_token_2022_buy_over_the_limit() {
    let mut readings = Vec::new();
    for legs in [
        Token2022Legs::Base,
        Token2022Legs::BaseWithFee,
        Token2022Legs::Quote,
        Token2022Legs::Both,
    ] {
        for hostile in [8, 9] {
            let take = token_2022_dust_take(BUY, hostile, legs, true);
            println!(
                "Token-2022 buy-side dust take, {legs:?} legs, {hostile} hostile vaults: {take:?}"
            );
            readings.push((format!("{legs:?} legs"), hostile, take));
        }
    }
    assert_buy_dust_takes(readings, TOKEN_2022_BUY_DUST_TAKE_CU);
}

/// The nine-hostile Buy as the taker bot and the TUI send it: behind the client
/// heap frame, with no platform fee. It drops the fee's ATA create and transfer
/// and fits the limit on these keys, on SPL-token legs and on each Token-2022
/// leg shape.
#[test]
fn a_buy_with_no_platform_fee_fits_the_limit_behind_nine_hostile_vaults() {
    let take = hostile_take(BUY, 9, false, Some(SWAP_HEAP_FRAME_BYTES));
    let mut readings = vec![("SPL".to_owned(), take)];
    for legs in [
        Token2022Legs::Base,
        Token2022Legs::BaseWithFee,
        Token2022Legs::Quote,
        Token2022Legs::Both,
    ] {
        let take = token_2022_dust_take(BUY, 9, legs, false);
        readings.push((format!("Token-2022 {legs:?}"), take));
    }
    for (legs, take) in &readings {
        println!("no-fee buy, {legs} legs, 9 hostile vaults: {take:?}");
    }
    for (legs, take) in readings {
        assert_eq!(take.dust_resting, 2 * N_LEVELS * 9);
        assert_eq!(take.legs, MAX_LEGS_PER_SWAP as usize);
        assert_eq!(take.honest, take.legs, "every dust entry is skipped");
        assert!(
            take.cu < u64::from(SWAP_COMPUTE_UNIT_LIMIT),
            "the no-fee buy on {legs} legs used {} CU, over the {SWAP_COMPUTE_UNIT_LIMIT} \
             clients send",
            take.cu
        );
    }
}

/// Each reading skipped all its dust, filled honest legs to the cap and came
/// in under `ceiling`. A known limit, pinned: with the platform fee, behind
/// eight hostile vaults a Buy fits the [`SWAP_COMPUTE_UNIT_LIMIT`] clients send, and behind nine it does
/// not, so it fails for compute at that limit. A change to the limit, the leg
/// cap or the walk that closes this fails here: assert the fit instead then.
fn assert_buy_dust_takes(readings: Vec<(String, u32, DustTake)>, ceiling: u64) {
    for (shape, hostile, take) in readings {
        let cu = take.cu;
        assert_eq!(take.dust_resting, 2 * N_LEVELS * hostile as usize);
        let honest_entries = 2 * N_LEVELS * (VAULTS - hostile) as usize;
        assert_eq!(take.legs, honest_entries.min(MAX_LEGS_PER_SWAP as usize));
        assert_eq!(take.honest, take.legs, "every dust entry is skipped");
        assert!(
            cu < ceiling,
            "the buy ({shape}, {hostile} hostile vaults) used {cu} CU, over its {ceiling} ceiling"
        );
        assert_eq!(
            cu > u64::from(SWAP_COMPUTE_UNIT_LIMIT),
            hostile == 9,
            "the buy ({shape}, {hostile} hostile vaults) used {cu} CU: which shapes overrun the \
             {SWAP_COMPUTE_UNIT_LIMIT} clients send has changed"
        );
    }
}

/// The Buy mirror of [`an_own_side_dust_take_fits_the_swap_compute_budget`]:
/// nine hostile vaults' one-atom asks on a cold book, each a skip.
#[test]
fn an_own_side_dust_buy_fits_the_swap_compute_budget() {
    let take = own_side_dust_take(BUY);
    println!("own-side dust buy: {take:?}");
    assert_eq!(take.dust_resting, N_LEVELS * 9, "every hostile ask rests");
    assert_eq!(take.legs, N_LEVELS, "every honest ask fills");
    assert_eq!(take.honest, take.legs, "every dust ask is skipped");
    assert!(
        take.cu < OWN_SIDE_DUST_BUY_CU,
        "the own-side dust buy used {} CU, over its {OWN_SIDE_DUST_BUY_CU} ceiling",
        take.cu
    );
}

/// Ten honest-sized vaults below price 1, where a one-atom Buy affords one
/// base atom that costs no whole quote atom, and their funded taker.
fn sub_one_book() -> (Fixture, Keypair) {
    let mut f = Fixture::bootstrap_first_bump();
    let reference = hostile_reference(BUY);
    open_vaults(&mut f, VAULTS, reference, SEED_BASE, SEED_QUOTE);
    let taker = f.first_bump_depositor(20_000_000, 50_000_000);
    (f, taker)
}

/// The Buy mirrors of [`a_one_atom_sell_ends_the_walk`] and
/// [`a_dust_sell_on_a_flipped_book_fits_a_bare_swap`]: guard 1f with the
/// taker cap binding ends the walk at the first ask, on a cold book and on a
/// fully flipped one.
#[test]
fn a_one_atom_buy_ends_the_walk_on_a_cold_and_a_flipped_book() {
    for (flipped, ceiling) in [
        (false, OLD_DUST_WALK_CU / 2),
        (true, common::DEFAULT_INSTRUCTION_CU),
    ] {
        let (mut f, taker) = sub_one_book();
        if flipped {
            flip_every_bid(&mut f, &taker, VAULTS);
        }
        let quote_ata = f.quote_ata(&taker.pubkey());
        let before = f.token_balance(&quote_ata);
        f.svm.expire_blockhash();
        let buy = f.swap_ix(&taker.pubkey(), BUY, 1, Price::INFINITY.as_u32(), 0);
        let meta = send_at_max_cu(&mut f, &taker, buy).expect("dust buy");
        let cu = meta.compute_units_consumed;
        println!("one-atom buy, flipped book {flipped}: {cu} CU, nothing filled");
        assert!(common::events::fills(&meta).is_empty(), "nothing fills");
        assert_eq!(f.token_balance(&quote_ata), before, "the atom stays put");
        assert!(cu < ceiling, "a dust buy must not walk the book: {cu} CU");
        // What the walk declined still rests, and starts below price 1.
        let resting = buy_prices(&f);
        let sides = if flipped { 2 } else { 1 };
        assert_eq!(resting.len(), sides * N_LEVELS * VAULTS as usize);
        assert!(resting[0] < Price::encode(10_000_000, 0).unwrap().as_u32());
    }
}

/// Every level of [`book_profile`] materializes to one atom of a leg this
/// size (12% of nine floors to one).
const DUST_ATOMS: u64 = 9;

/// A hostile vault's reference, ahead of the honest 1.0850 on the walk of a
/// take on `side`, and across 1 so a one-atom level prices to zero input: 1.2
/// for a Sell, whose quote atom buys back no whole base atom, and 0.9 for a
/// Buy, whose base atom costs no whole quote atom.
fn hostile_reference(side: u8) -> u32 {
    let price = if side == SELL {
        Price::encode(12_000_000, 0)
    } else {
        Price::encode(90_000_000, -1)
    };
    price.unwrap().as_u32()
}

/// The side opposite `side`.
fn opposite(side: u8) -> u8 {
    if side == SELL {
        BUY
    } else {
        SELL
    }
}

/// Open `count` vaults at `reference`, each seeded with `base` / `quote`.
fn open_vaults(f: &mut Fixture, count: u32, reference: u32, base: u64, quote: u64) {
    let auth = f.authority.insecure_clone();
    for _ in 0..count {
        let sector = f.market_header().active_count.get();
        let leader = f.funded_keypair(10 * common::SIGNER_FUNDING_LAMPORTS);
        f.create_vault(0, auth.pubkey(), false, leader.pubkey())
            .expect("vault");
        f.set_reference_price(&auth, sector, reference, 0)
            .expect("ref");
        f.set_liquidity_profile(&auth, sector, book_profile())
            .expect("profile");
        f.deposit_leader_as(&leader, sector, base, quote, base, quote)
            .expect("seed");
        f.svm.expire_blockhash();
    }
}

/// Fill one level of every vault on the book from the side opposite a take
/// on `side`, so it flips onto the side that take walks. The limit is the
/// level's price on sector `sector`'s ladder and `budget` the input spent;
/// returns the legs filled.
fn flip_level(
    f: &mut Fixture,
    taker: &Keypair,
    side: u8,
    sector: u32,
    level: usize,
    budget: u64,
) -> usize {
    let remaining = f.vault(sector).remaining;
    let limit = if side == SELL {
        remaining.asks[level].price
    } else {
        remaining.bids[level].price
    };
    f.svm.expire_blockhash();
    let flip = f.swap_ix(&taker.pubkey(), opposite(side), budget, limit.as_u32(), 1);
    let meta = send_at_max_cu(f, taker, flip).expect("flip one level");
    common::events::fills(&meta).len()
}

/// Materialize every ladder without filling: a one-atom take opposite `side`
/// that its `min_out` reverts softly.
fn prime_ladders(f: &mut Fixture, taker: &Keypair, side: u8) {
    let limit = if side == SELL {
        Price::INFINITY
    } else {
        Price::ZERO
    };
    let prime = f.swap_ix(&taker.pubkey(), opposite(side), 1, limit.as_u32(), u64::MAX);
    send_at_max_cu(f, taker, prime).expect("priming revert");
}

/// What [`take_the_book`] read: the take's legs, the legs that came from
/// the honest sectors, the dust entries still resting on the hostile
/// sectors' walked side after it, and its CU.
#[derive(Debug)]
struct DustTake {
    legs: usize,
    honest: usize,
    dust_resting: usize,
    cu: u64,
}

/// The whole-balance take on `side`, paying the platform fee when `with_fee`,
/// of a book whose hostile
/// vaults are sectors `0..honest_from`. A skip leaves an entry where it
/// rests, so counting the hostile entries on the walked side afterwards (own
/// levels and the opposite side's flipped ones) is what proves the take had
/// that much dust to skip.
fn take_the_book(
    f: &mut Fixture,
    taker: &Keypair,
    side: u8,
    honest_from: u32,
    with_fee: bool,
    heap_bytes: Option<u32>,
) -> DustTake {
    let meta =
        whole_balance_take(f, taker, side, with_fee, heap_bytes).expect("the take completes");
    let fills = common::events::fills(&meta);
    let honest = fills
        .iter()
        .filter(|e| e.sector_idx.get() >= honest_from)
        .count();
    let dust_resting = (0..honest_from)
        .map(|sector| {
            let r = f.vault(sector).remaining;
            let (own, flipped) = if side == SELL {
                (r.bids, r.asks)
            } else {
                (r.asks, r.bids)
            };
            (0..N_LEVELS)
                .map(|l| {
                    usize::from(own[l].size.get() > 0) + usize::from(flipped[l].flip_size.get() > 0)
                })
                .sum::<usize>()
        })
        .sum();
    DustTake {
        legs: fills.len(),
        honest,
        dust_resting,
        cu: meta.compute_units_consumed,
    }
}

/// Nine hostile vaults quote one-atom levels on the side a take on `side`
/// walks, ahead of one honest vault, on a cold book. The take skips each of
/// the 72 dust levels (one atom prices to zero input at
/// [`hostile_reference`], so guard 1f skips the level-capped leg) and fills
/// the honest vault's eight.
fn own_side_dust_take(side: u8) -> DustTake {
    let mut f = Fixture::bootstrap_first_bump();
    open_vaults(&mut f, 9, hostile_reference(side), DUST_ATOMS, DUST_ATOMS);
    open_vaults(&mut f, 1, ref_bits(), SEED_BASE, SEED_QUOTE);
    let taker = f.first_bump_depositor(20_000_000, 50_000_000);
    take_the_book(&mut f, &taker, side, 9, true, None)
}

/// The dust take on SPL-token legs: `hostile` vaults, each with both
/// walked-side counters of every level at one atom (own levels, plus the
/// opposite side's filled one atom each so they flip to one-atom levels),
/// ahead of the rest of the ten flipped the same way. The take skips the 16
/// dust entries of each, then fills the cap's legs on the honest vaults,
/// paying the platform fee when `with_fee` and behind a `RequestHeapFrame`
/// for `heap_bytes` when given. Nine is the most hostile vaults that leave
/// enough honest entries to fill the cap.
fn hostile_take(side: u8, hostile: u32, with_fee: bool, heap_bytes: Option<u32>) -> DustTake {
    let mut f = Fixture::bootstrap_first_bump();
    let taker = f.first_bump_depositor(20_000_000, 50_000_000);
    dust_take(f, &taker, side, hostile, with_fee, heap_bytes, |_| {})
}

/// [`hostile_take`]'s book, with `hostile` of its ten vaults dust and the rest
/// honest, every vault flipped the same way, taken on `side` by `taker` on
/// `f`; `before_take` runs on the built book just before the take.
fn dust_take(
    mut f: Fixture,
    taker: &Keypair,
    side: u8,
    hostile: u32,
    with_fee: bool,
    heap_bytes: Option<u32>,
    before_take: impl FnOnce(&mut Fixture),
) -> DustTake {
    let reference = hostile_reference(side);
    open_vaults(&mut f, hostile, reference, DUST_ATOMS, DUST_ATOMS);
    prime_ladders(&mut f, taker, side);
    for level in 0..N_LEVELS {
        assert_eq!(
            flip_level(&mut f, taker, side, 0, level, 100),
            hostile as usize,
            "one atom a vault"
        );
    }
    // The honest vaults open only now, so the one-atom flips above never
    // reached their better prices.
    let honest = VAULTS - hostile;
    open_vaults(&mut f, honest, ref_bits(), SEED_BASE, SEED_QUOTE);
    prime_ladders(&mut f, taker, side);
    // The taker's whole quote for a Sell's book; a Buy's flips spend base.
    let budget = if side == SELL { 50_000_000 } else { 10_000_000 };
    for level in 0..N_LEVELS {
        assert_eq!(
            flip_level(&mut f, taker, side, hostile, level, budget),
            honest as usize
        );
    }
    before_take(&mut f);
    take_the_book(&mut f, taker, side, hostile, with_fee, heap_bytes)
}

/// Which legs of a [`token_2022_dust_take`] are Token-2022 mints.
#[derive(Clone, Copy, Debug)]
enum Token2022Legs {
    /// The quote leg, no extensions.
    Quote,
    /// The quote leg, with a 1% transfer fee that bites only once the book
    /// is built: the Sell's quote payouts and platform fee pay it, and its
    /// base input is SPL, so the take still settles.
    QuoteWithFee,
    /// The base leg, no extensions.
    Base,
    /// The base leg with the same fee: the mirror on a Buy, whose base
    /// payouts and platform fee pay it and whose quote input is SPL.
    BaseWithFee,
    /// Both legs.
    Both,
}

/// The transfer fee the fee-bearing [`Token2022Legs`] activate.
const LEG_FEE_BPS: u16 = 100;

/// A dust take on `side` of `hostile` vaults with `legs` on Token-2022, behind the
/// client heap frame. Its mints and taker are not ground to first-bump ATAs
/// (the grind knows only SPL-token legs); the fixed test keys still fix the
/// reading.
fn token_2022_dust_take(side: u8, hostile: u32, legs: Token2022Legs, with_fee: bool) -> DustTake {
    let authority = common::test_keypair();
    let mut svm = common::deploy_with_authority(&authority);
    let t22 = (common::TOKEN_2022_PROGRAM_ID, true);
    let spl = (common::SPL_TOKEN_PROGRAM_ID, false);
    let ((base_program, base_t22), (quote_program, quote_t22)) = match legs {
        Token2022Legs::Quote | Token2022Legs::QuoteWithFee => (spl, t22),
        Token2022Legs::Base | Token2022Legs::BaseWithFee => (t22, spl),
        Token2022Legs::Both => (t22, t22),
    };
    let base_fee = matches!(legs, Token2022Legs::BaseWithFee);
    let quote_fee = matches!(legs, Token2022Legs::QuoteWithFee);
    let mint = |svm: &mut LiteSVM, t22: bool, fee: bool| match (t22, fee) {
        (false, _) => common::create_spl_mint(svm, &authority),
        (true, false) => common::create_token2022_mint(svm, &authority),
        (true, true) => common::create_token2022_mint_with(
            svm,
            &authority,
            &[ExtensionType::TransferFeeConfig],
            None,
            |m, a| vec![common::transfer_fee_config_ix(m, a, 0)],
        ),
    };
    let base_mint = mint(&mut svm, base_t22, base_fee);
    let quote_mint = mint(&mut svm, quote_t22, quote_fee);
    let mut f = Fixture::bootstrap_with_legs(
        svm,
        authority.insecure_clone(),
        (base_mint, base_program),
        (quote_mint, quote_program),
    );
    let taker = f.funded_depositor(20_000_000, 50_000_000);
    let frame = Some(SWAP_HEAP_FRAME_BYTES);
    dust_take(f, &taker, side, hostile, with_fee, frame, |f| {
        for (fee, mint) in [(base_fee, base_mint), (quote_fee, quote_mint)] {
            if fee {
                let auth = f.authority.insecure_clone();
                common::activate_transfer_fee(&mut f.svm, &auth, &mint, LEG_FEE_BPS);
            }
        }
    })
}

fn ref_bits() -> u32 {
    Price::encode(10_850_000, 0).unwrap().as_u32()
}

/// What [`cold_take_to_the_leg_cap`] measured on one side.
#[derive(Default)]
struct ColdCeiling {
    /// The most legs a sized take completed.
    legs: usize,
    /// The costliest completing take's CU.
    cu: u64,
    /// The most legs a take completed within
    /// [`common::DEFAULT_INSTRUCTION_CU`].
    legs_in_default: usize,
    /// The take stranding one atom past `MAX_LEGS_PER_SWAP - 1` legs: its
    /// legs and CU.
    stranded: (usize, u64),
    /// The take with a budget for the whole book: its legs and CU.
    whole_book: (usize, u64),
}

/// A one-atom sell on a fully flipped ten-vault book, the most entries a
/// sell can see (every vault's own bids plus every ask flipped to a bid).
///
/// One base atom buys a quote atom at any bid above 1, but that quote atom
/// buys back no whole base atom, so guard 1f fires with the taker cap
/// binding and the walk ends at the first entry. Skipping on instead
/// visited all 160 for ~404k CU and nothing filled; ended, the take fits
/// what a bare `swap` gets.
#[test]
fn a_dust_sell_on_a_flipped_book_fits_a_bare_swap() {
    let (mut f, taker) = ten_vault_book();
    let prime = f.swap_ix(&taker.pubkey(), BUY, 1, Price::INFINITY.as_u32(), u64::MAX);
    send_at_max_cu(&mut f, &taker, prime).expect("priming revert");
    for level in 0..N_LEVELS {
        let limit = f.vault(0).remaining.asks[level].price.as_u32();
        let buy = f.swap_ix(&taker.pubkey(), BUY, 50_000_000, limit, 1);
        let meta = send_at_max_cu(&mut f, &taker, buy).expect("flip one level");
        assert_eq!(common::events::fills(&meta).len(), VAULTS as usize);
    }
    let entries: usize = (0..VAULTS)
        .map(|i| {
            let v = f.vault(i);
            (0..N_LEVELS)
                .map(|l| {
                    usize::from(v.remaining.bids[l].size.get() > 0)
                        + usize::from(v.remaining.asks[l].flip_size.get() > 0)
                })
                .sum::<usize>()
        })
        .sum();
    assert_eq!(entries, 2 * N_LEVELS * VAULTS as usize, "every ask flipped");

    let dust = f.swap_ix(&taker.pubkey(), SELL, 1, Price::ZERO.as_u32(), 0);
    let meta = send_at_max_cu(&mut f, &taker, dust).expect("dust sell");
    let cu = meta.compute_units_consumed;
    println!("dust sell over {entries} flipped-book entries: {cu} CU, nothing filled");
    assert!(
        common::events::fills(&meta).is_empty(),
        "a dust sell fills nothing"
    );
    assert!(
        cu < common::DEFAULT_INSTRUCTION_CU,
        "the dust sell used {cu} CU, over the {} a bare swap gets",
        common::DEFAULT_INSTRUCTION_CU
    );
}

/// Flip every bid level of a book of `vaults` equal vaults to a resting
/// ask, so a Buy then collects `2 × N_LEVELS` entries a vault. A reverted
/// sell first materializes every ladder without filling, so the per-level
/// limit prices can be read off the book; its CU, the cold-book cost
/// (every vault flushed, nothing filled), is returned. The sells then go
/// one level at a time, a leg a vault each.
fn flip_every_bid(f: &mut Fixture, taker: &Keypair, vaults: u32) -> u64 {
    let prime = f.swap_ix(&taker.pubkey(), SELL, 1, Price::ZERO.as_u32(), u64::MAX);
    let flush_cu = send_at_max_cu(f, taker, prime)
        .expect("priming revert")
        .compute_units_consumed;
    for level in 0..N_LEVELS {
        let limit = f.vault(0).remaining.bids[level].price.as_u32();
        let sell = f.swap_ix(&taker.pubkey(), SELL, 20_000_000, limit, 1);
        let meta = send_at_max_cu(f, taker, sell).expect("flip one level");
        assert_eq!(common::events::fills(&meta).len(), vaults as usize);
    }
    assert_eq!(
        buy_prices(f).len(),
        2 * N_LEVELS * vaults as usize,
        "every bid flipped"
    );
    flush_cu
}

/// The taker's whole balance of its input leg taken on `side` with no
/// limit, declaring the market's maximum platform fee to a new integrator,
/// so the heap also holds the fee's ATA create, its transfer and its
/// `PlatformFeeEvent` after the legs — the most a take allocates. Sent
/// behind a `RequestHeapFrame` for `heap_bytes` when given. A completed
/// take must have paid the fee.
fn fee_bearing_take(
    f: &mut Fixture,
    taker: &Keypair,
    side: u8,
    heap_bytes: Option<u32>,
) -> Result<TransactionMetadata, String> {
    whole_balance_take(f, taker, side, true, heap_bytes)
}

/// [`fee_bearing_take`], declaring no platform fee unless `with_fee`.
fn whole_balance_take(
    f: &mut Fixture,
    taker: &Keypair,
    side: u8,
    with_fee: bool,
    heap_bytes: Option<u32>,
) -> Result<TransactionMetadata, String> {
    let integrator = f.funded_keypair(common::SIGNER_FUNDING_LAMPORTS);
    let fee_bps = f.market_header().max_platform_fee_bps.get();
    assert!(fee_bps > 0, "the fixture market allows a platform fee");
    let (budget, limit) = if side == BUY {
        (
            f.token_balance(&f.quote_ata(&taker.pubkey())),
            Price::INFINITY,
        )
    } else {
        (f.token_balance(&f.base_ata(&taker.pubkey())), Price::ZERO)
    };
    f.svm.expire_blockhash();
    let fee = with_fee.then(|| integrator.pubkey());
    let take = f.swap_ix_with_fee(
        &taker.pubkey(),
        side,
        budget,
        limit.as_u32(),
        1,
        fee.as_ref(),
        if with_fee { fee_bps } else { 0 },
    );
    let meta = send_with_heap(f, taker, heap_bytes, take)?;
    if with_fee {
        assert!(
            f.token_balance(&f.platform_fee_ata(&integrator.pubkey(), side)) > 0,
            "the platform fee is paid"
        );
    }
    Ok(meta)
}

/// Every price a Buy would meet on the book, ascending: each vault's own
/// asks and each bid level's flipped ask.
fn buy_prices(f: &Fixture) -> Vec<u32> {
    let mut prices = Vec::new();
    for i in 0..f.market_header().active_count.get() {
        let v = f.vault(i);
        for l in 0..N_LEVELS {
            if v.remaining.asks[l].size.get() > 0 {
                prices.push(v.remaining.asks[l].price.as_u32());
            }
            if v.remaining.bids[l].flip_size.get() > 0 {
                prices.push(v.remaining.bids[l].flip_price.as_u32());
            }
        }
    }
    prices.sort_unstable();
    prices
}
