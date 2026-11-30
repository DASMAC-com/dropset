//! Orca's own quote crate, held to Orca's own program: `orca_whirlpools_core`'s
//! `swap_quote_by_input_token` must give, unit for unit, the amounts mainnet's
//! Whirlpool program moved in a simulated swap against the same state.
//!
//! The node's Orca adapter quotes with that crate and writes no swap math of
//! its own, so this is the test that the crate's quotes are the program's. The
//! fixtures (`tests/fixtures/orca_quote/`, see its README) hold each tracked
//! pool's accounts at one slot and, per swap, what a `simulateTransaction` of
//! a `swap_v2` at that state returned. The comparison is exact equality, never
//! a tolerance: a mismatch is a finding to report with its inputs.
//!
//! Every captured size is checked in both directions, from one whole token up
//! to sizes crossing initialized ticks into the next tick arrays, and the
//! sizes the program refused for running past its tick arrays must fail to
//! quote too. Neither pool is an adaptive-fee pool (neither has an `Oracle`
//! account) and neither mint is a Token-2022 mint, so the quote takes no
//! oracle and no transfer fee; the test asserts both rather than assume them.

#![cfg(feature = "orca")]

use std::path::PathBuf;

use orca_whirlpools_client::{TickArray, Whirlpool};
use orca_whirlpools_core::{
    swap_quote_by_input_token, TickArrayFacade, TickArrays, TickFacade, WhirlpoolFacade,
    INVALID_TICK_ARRAY_SEQUENCE, TICK_ARRAY_SIZE,
};
use serde_json::Value;

/// The classic SPL Token program: both mints of both pools are its.
const TOKEN_PROGRAM: &str = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA";
/// A classic SPL mint's size. A Token-2022 mint carrying any extension (a
/// transfer fee among them) is longer.
const MINT_LEN: usize = 82;

/// One pool's captured state and simulated swaps.
struct Capture {
    manifest: Value,
    whirlpool: WhirlpoolFacade,
    tick_arrays: [TickArrayFacade; 5],
    /// Mint A's and mint B's account data.
    mints: [Vec<u8>; 2],
}

impl Capture {
    fn load(name: &'static str) -> Self {
        let dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures/orca_quote")
            .join(name);
        let read = |file: &str| {
            std::fs::read(dir.join(file)).unwrap_or_else(|e| panic!("{name}/{file}: {e}"))
        };
        let manifest: Value = serde_json::from_slice(&read("capture.json")).unwrap();

        let whirlpool = Whirlpool::from_bytes(&read("whirlpool.bin")).unwrap();
        let arrays: Vec<TickArrayFacade> = manifest["tick_arrays"]
            .as_array()
            .unwrap()
            .iter()
            .map(|entry| match entry["account"]["file"].as_str() {
                Some(file) => TickArray::from_bytes(&read(file)).unwrap().into(),
                // An uninitialized array holds no liquidity; the SDK quotes
                // over it as all-default ticks. (Every array in both
                // captures exists, so this arm is for a recapture.)
                None => TickArrayFacade {
                    start_tick_index: entry["start_tick_index"].as_i64().unwrap() as i32,
                    ticks: [TickFacade::default(); TICK_ARRAY_SIZE],
                },
            })
            .collect();
        let mints = [read("mint_a.bin"), read("mint_b.bin")];
        Capture {
            manifest,
            whirlpool: whirlpool.into(),
            tick_arrays: arrays.try_into().expect("five tick arrays"),
            mints,
        }
    }

    /// Every initialized tick index the five arrays hold.
    fn initialized_ticks(&self) -> Vec<i32> {
        let spacing = i32::from(self.whirlpool.tick_spacing);
        self.tick_arrays
            .iter()
            .flat_map(|array| {
                array
                    .ticks
                    .iter()
                    .enumerate()
                    .filter(|(_, tick)| tick.initialized)
                    .map(move |(i, _)| array.start_tick_index + i as i32 * spacing)
            })
            .collect()
    }
}

/// What a check found in one direction: swaps matched, refusals matched, and
/// the most initialized ticks one swap crossed.
#[derive(Default, Debug)]
struct Tally {
    matched: usize,
    refused: usize,
    most_ticks_crossed: usize,
}

fn check(name: &'static str) -> [Tally; 2] {
    let capture = Capture::load(name);
    let manifest = &capture.manifest;

    // No oracle and no Token-2022 mint: the quote's `None`s are the truth.
    assert!(
        manifest["oracle"]["account"].is_null(),
        "{name}: has an oracle, so an adaptive fee"
    );
    for (mint, data) in ["mint_a", "mint_b"].iter().zip(&capture.mints) {
        assert_eq!(
            manifest[mint]["account"]["owner"], TOKEN_PROGRAM,
            "{name}: {mint} is not a classic SPL mint"
        );
        assert_eq!(data.len(), MINT_LEN, "{name}: {mint} carries extensions");
    }

    let initialized = capture.initialized_ticks();
    let start_tick = capture.whirlpool.tick_current_index;
    let mut tallies = [Tally::default(), Tally::default()];
    for swap in manifest["swaps"].as_array().unwrap() {
        let a_to_b = swap["a_to_b"].as_bool().unwrap();
        let amount = swap["amount"].as_u64().unwrap();
        let tally = &mut tallies[usize::from(!a_to_b)];
        let timestamp = swap["clock_unix_timestamp"]
            .as_u64()
            .unwrap_or(manifest["unix_timestamp"].as_u64().unwrap());
        let quote = swap_quote_by_input_token(
            amount,
            a_to_b,
            0,
            capture.whirlpool,
            None,
            TickArrays::from(capture.tick_arrays),
            timestamp,
            None,
            None,
        );

        if !swap["error"].is_null() {
            // The crate's own name for running past the supplied arrays.
            assert_eq!(
                quote.as_ref().err().copied(),
                Some(INVALID_TICK_ARRAY_SEQUENCE),
                "{name}: the program ran out of tick arrays for {amount} (a_to_b {a_to_b}) but the crate gave {quote:?}"
            );
            tally.refused += 1;
            continue;
        }

        let quote = quote
            .unwrap_or_else(|e| panic!("{name}: no quote for {amount} (a_to_b {a_to_b}): {e}"));
        let simulated = (
            swap["amount_in"].as_u64().unwrap(),
            swap["amount_out"].as_u64().unwrap(),
        );
        assert_eq!(
            (quote.token_in, quote.token_est_out),
            simulated,
            "{name}: quote (in, out) differs from the simulated swap for {amount} (a_to_b {a_to_b})"
        );
        // A static-fee pool charges one rate throughout.
        assert_eq!(
            quote.trade_fee_rate_min, quote.trade_fee_rate_max,
            "{name}: the fee rate moved"
        );
        assert_eq!(
            u32::from(capture.whirlpool.fee_rate),
            quote.trade_fee_rate_min,
            "{name}: not the pool's fee rate"
        );

        // Initialized ticks crossed between the start and the tick the
        // program's post-state ended on.
        let end_tick = swap["post_tick_current_index"].as_i64().unwrap() as i32;
        let crossed = initialized
            .iter()
            .filter(|&&t| {
                if a_to_b {
                    end_tick < t && t <= start_tick
                } else {
                    start_tick < t && t <= end_tick
                }
            })
            .count();
        tally.matched += 1;
        tally.most_ticks_crossed = tally.most_ticks_crossed.max(crossed);
    }

    for (direction, tally) in ["a_to_b", "b_to_a"].iter().zip(&tallies) {
        assert!(
            tally.matched >= 4,
            "{name} {direction}: too few swaps captured: {tally:?}"
        );
        assert!(
            tally.most_ticks_crossed > 0,
            "{name} {direction}: no swap from tick {start_tick} crossed an initialized tick ({initialized:?}): {tally:?}"
        );
    }
    tallies
}

#[test]
fn eurc_usdc_quotes_equal_the_programs_simulated_swaps() {
    let [a_to_b, b_to_a] = check("eurc_usdc");
    assert!(
        a_to_b.refused > 0 && b_to_a.refused > 0,
        "no refusal captured to compare"
    );
}

#[test]
fn tgbp_usdc_quotes_equal_the_programs_simulated_swaps() {
    // Selling tGBP, the largest non-vault holder's 42,171 tGBP ran out before the tick
    // arrays did, so no a-to-b refusal was captured to compare.
    let [_, b_to_a] = check("tgbp_usdc");
    assert!(b_to_a.refused > 0, "no refusal captured to compare");
}
