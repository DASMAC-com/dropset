use std::sync::Arc;

use orca_whirlpools_client::{Whirlpool, WhirlpoolRewardInfo, WHIRLPOOL_DISCRIMINATOR};
use orca_whirlpools_core::{
    AdaptiveFeeConstantsFacade, AdaptiveFeeVariablesFacade, OracleFacade, TickArrayFacade,
    TickFacade, TransferFee, TICK_ARRAY_SIZE,
};
use solana_pubkey::Pubkey;

use super::*;
use crate::model::{ChainCosts, Costs, Mark, MarketId, Quote, StateVersion};
use crate::orca::arrays::{ArrayState, HeldArray};
use crate::orca::chain::{ChainClock, FeeStep, MintAccount, MintFees, TokenProgram};
use crate::orca::snapshot::{body, fee_in, ArrayPart, MintPart, WhirlpoolParts};

/// The pool's address.
const POOL: Pubkey = Pubkey::new_from_array([9; 32]);
/// The pool's token A.
const MINT_A: Pubkey = Pubkey::new_from_array([2; 32]);
/// The pool's token B.
const MINT_B: Pubkey = Pubkey::new_from_array([4; 32]);
/// The chain's time on the clock, in seconds; Orca's cases' `now`.
const NOW: u64 = 1_700_000_000;
/// When the node read that clock, in microseconds.
const READ: u64 = 5_000_000;
/// The sqrt price of tick 0, the price every one of Orca's cases starts at.
const TICK_ZERO_PRICE: u128 = 1 << 64;

fn market() -> MarketId {
    MarketId::parse("orca:SOL-USDC").unwrap()
}

/// A pool account at tick 0; an adaptive fee when the fee-tier seed is not
/// the tick spacing.
fn pool(tick_spacing: u16, seed: u16, fee_rate: u16, liquidity: u128) -> Whirlpool {
    let reward = WhirlpoolRewardInfo {
        mint: Pubkey::default(),
        vault: Pubkey::default(),
        extension: [0; 32],
        emissions_per_second_x64: 0,
        growth_global_x64: 0,
    };
    Whirlpool {
        discriminator: WHIRLPOOL_DISCRIMINATOR,
        whirlpools_config: Pubkey::new_from_array([1; 32]),
        whirlpool_bump: [254],
        tick_spacing,
        fee_tier_index_seed: seed.to_le_bytes(),
        fee_rate,
        protocol_fee_rate: 1300,
        liquidity,
        sqrt_price: TICK_ZERO_PRICE,
        tick_current_index: 0,
        protocol_fee_owed_a: 0,
        protocol_fee_owed_b: 0,
        token_mint_a: MINT_A,
        token_vault_a: Pubkey::new_from_array([3; 32]),
        fee_growth_global_a: 0,
        token_mint_b: MINT_B,
        token_vault_b: Pubkey::new_from_array([5; 32]),
        fee_growth_global_b: 0,
        reward_last_updated_timestamp: 0,
        reward_infos: [reward.clone(), reward.clone(), reward],
    }
}

fn held(array: TickArrayFacade) -> ArrayPart {
    ArrayPart {
        held: HeldArray {
            start: array.start_tick_index,
            state: ArrayState::Present(Arc::new(array)),
        },
        pool: Some(POOL),
    }
}

fn mint(address: Pubkey, transfer_fee: Option<MintFees>) -> MintPart {
    MintPart {
        address,
        account: MintAccount {
            decimals: 6,
            program: TokenProgram::Token,
            transfer_fee,
        },
    }
}

/// A copy of `pool` holding `arrays`, with the base as token A or B.
fn snapshot(
    pool: Whirlpool,
    arrays: Vec<ArrayPart>,
    oracle: Option<OracleFacade>,
    base_is_a: bool,
) -> WhirlpoolSnapshot {
    let (base, quote) = if base_is_a {
        (MINT_A, MINT_B)
    } else {
        (MINT_B, MINT_A)
    };
    WhirlpoolSnapshot::new(WhirlpoolParts {
        market: market(),
        version: StateVersion {
            generation: 0,
            count: 7,
            mark: Mark::Slot(400),
        },
        received: UnixMicros(6_000_000),
        address: POOL,
        pool,
        arrays,
        oracle,
        base: mint(base, None),
        quote: mint(quote, None),
        clock: ChainClock {
            slot: 399,
            epoch: 700,
            unix_timestamp: i64::try_from(NOW).unwrap(),
        },
        clock_read: UnixMicros(READ),
    })
    .unwrap()
}

/// A cost state holding blank chain costs for the market.
fn costs() -> CostState {
    let chain = ChainCosts::default().with([(market(), Costs::NONE)]);
    CostState::new(Arc::default(), Arc::new(chain))
}

fn request(side: Side, amount: Specified) -> QuoteRequest {
    QuoteRequest {
        side,
        amount,
        now: UnixMicros(READ),
    }
}

// Orca's own swap-quote cases: the inline tests of the core crate's
// `quote/swap.rs` (version 2.1.1), as data. Left out is its one case about
// running out of tick arrays,
// `test_swap_quote_throws_if_tick_array_sequence_holds_insufficient_liquidity`:
// it hands the crate five arrays where the node hands the program's three,
// so its expected sizes do not apply. The other eleven are here.

/// Orca's plain pool: tick spacing 2, a 0.3% fee, and either ample
/// liquidity or a thin 265,000.
fn orca_pool(ample: bool) -> Whirlpool {
    pool(2, 2, 3000, if ample { 100_000_000 } else { 265_000 })
}

/// Orca's five arrays around tick 0, every tick initialized, its net
/// liquidity +1,000 below zero and −1,000 from zero up.
fn orca_arrays() -> Vec<ArrayPart> {
    [-352, -176, 0, 176, 352]
        .into_iter()
        .map(|start: i32| {
            let liquidity_net = if start < 0 { 1000 } else { -1000 };
            held(TickArrayFacade {
                start_tick_index: start,
                ticks: [TickFacade {
                    initialized: true,
                    liquidity_net,
                    ..TickFacade::default()
                }; TICK_ARRAY_SIZE],
            })
        })
        .collect()
}

/// Orca's adaptive-fee pool: tick spacing 64, a 0.1% base fee.
fn orca_adaptive_pool(liquidity: u128) -> Whirlpool {
    pool(64, 128 + 64, 1000, liquidity)
}

/// Orca's five empty arrays around tick 0, the one at 0 optionally with one
/// initialized tick: full-range liquidity.
fn orca_empty_arrays(tick: Option<(usize, i128)>) -> Vec<ArrayPart> {
    [-11_264, -5_632, 0, 5_632, 11_264]
        .into_iter()
        .map(|start: i32| {
            let mut ticks = [TickFacade::default(); TICK_ARRAY_SIZE];
            if let (0, Some((index, liquidity_net))) = (start, tick) {
                *ticks.get_mut(index).unwrap() = TickFacade {
                    initialized: true,
                    liquidity_net,
                    ..TickFacade::default()
                };
            }
            held(TickArrayFacade {
                start_tick_index: start,
                ticks,
            })
        })
        .collect()
}

/// Orca's oracle: the given trade-enable time and adaptive-fee variables.
fn orca_oracle(
    trade_enable_timestamp: u64,
    last_reference_update_timestamp: u64,
    last_major_swap_timestamp: u64,
    volatility_reference: u32,
    volatility_accumulator: u32,
) -> OracleFacade {
    OracleFacade {
        trade_enable_timestamp,
        adaptive_fee_constants: AdaptiveFeeConstantsFacade {
            filter_period: 30,
            decay_period: 600,
            adaptive_fee_control_factor: 5_000,
            reduction_factor: 500,
            max_volatility_accumulator: 88 * 3 * 10_000,
            tick_group_size: 64,
            major_swap_threshold_ticks: 64,
        },
        adaptive_fee_variables: AdaptiveFeeVariablesFacade {
            last_reference_update_timestamp,
            last_major_swap_timestamp,
            volatility_reference,
            tick_group_index_reference: 0,
            volatility_accumulator,
        },
    }
}

/// One of Orca's cases: its pool, arrays and oracle, its call, and the
/// figures it expects.
struct OrcaCase {
    name: &'static str,
    pool: Whirlpool,
    arrays: Vec<ArrayPart>,
    oracle: Option<OracleFacade>,
    exact_in: bool,
    specified_token_a: bool,
    amount: u64,
    amount_in: u64,
    amount_out: u64,
    trade_fee: u64,
}

fn orca_cases() -> Vec<OrcaCase> {
    let plain = |name, ample, exact_in, specified_token_a, (amount_in, amount_out, fee)| OrcaCase {
        name,
        pool: orca_pool(ample),
        arrays: orca_arrays(),
        oracle: None,
        exact_in,
        specified_token_a,
        amount: 1000,
        amount_in,
        amount_out,
        trade_fee: fee,
    };
    vec![
        plain("exact_in_a_to_b_simple", true, true, true, (1000, 996, 3)),
        plain("exact_in_a_to_b", false, true, true, (1000, 920, 38)),
        plain("exact_in_b_to_a_simple", true, true, false, (1000, 996, 3)),
        plain("exact_in_b_to_a", false, true, false, (1000, 918, 39)),
        plain(
            "exact_out_a_to_b_simple",
            true,
            false,
            false,
            (1005, 1000, 4),
        ),
        plain("exact_out_a_to_b", false, false, false, (1088, 1000, 42)),
        plain(
            "exact_out_b_to_a_simple",
            true,
            false,
            true,
            (1005, 1000, 4),
        ),
        plain("exact_out_b_to_a", false, false, true, (1088, 1000, 42)),
        OrcaCase {
            name: "adaptive_fee::exact_in_a_to_b_simple",
            pool: orca_adaptive_pool(1_000_000),
            arrays: orca_empty_arrays(None),
            oracle: Some(orca_oracle(NOW, NOW, NOW, 0, 0)),
            exact_in: true,
            specified_token_a: true,
            amount: 150_000,
            amount_in: 150_000,
            amount_out: 122_534,
            trade_fee: 10_312,
        },
        OrcaCase {
            name: "adaptive_fee::exact_in_a_to_b_decay",
            pool: orca_adaptive_pool(1_000_000),
            arrays: orca_empty_arrays(None),
            oracle: Some(orca_oracle(NOW, NOW - 600, NOW - 600, 100_000, 100_000)),
            exact_in: true,
            specified_token_a: true,
            amount: 150_000,
            amount_in: 150_000,
            amount_out: 122_534,
            trade_fee: 10_312,
        },
        OrcaCase {
            name: "adaptive_fee::exact_in_b_to_a_simple",
            pool: orca_adaptive_pool(1_500_000),
            arrays: orca_empty_arrays(Some((22, -500_000))),
            oracle: Some(orca_oracle(NOW, NOW, NOW, 0, 0)),
            exact_in: true,
            specified_token_a: false,
            amount: 150_000,
            amount_in: 150_000,
            amount_out: 129_866,
            trade_fee: 7_456,
        },
    ]
}

/// The request that states `amount` of token A or B, exact in or out, for
/// a copy whose base is token A or not.
fn orca_request(case: &OrcaCase, base_is_a: bool) -> QuoteRequest {
    let states_base = case.specified_token_a == base_is_a;
    let amount = Amount(u128::from(case.amount));
    let (side, amount) = match (case.exact_in, states_base) {
        (true, true) => (Side::SellBase, Specified::ExactIn(amount)),
        (true, false) => (Side::BuyBase, Specified::ExactIn(amount)),
        (false, true) => (Side::BuyBase, Specified::ExactOut(amount)),
        (false, false) => (Side::SellBase, Specified::ExactOut(amount)),
    };
    request(side, amount)
}

#[test]
fn orcas_own_cases_give_orcas_figures() {
    let cases = orca_cases();
    assert_eq!(cases.len(), 11);
    for case in cases {
        for base_is_a in [true, false] {
            let copy = snapshot(
                case.pool.clone(),
                case.arrays.clone(),
                case.oracle,
                base_is_a,
            );
            let req = orca_request(&case, base_is_a);
            assert_eq!(
                specified_token_a(&req, base_is_a),
                case.specified_token_a,
                "{}",
                case.name
            );
            let answer = copy.quote_at(&req, &costs(), NOW).unwrap();
            let figures = (answer.amount_in, answer.amount_out, answer.venue_fee.amount);
            let expected = (
                Amount(u128::from(case.amount_in)),
                Amount(u128::from(case.amount_out)),
                Amount(u128::from(case.trade_fee)),
            );
            assert_eq!(figures, expected, "{} base_is_a {base_is_a}", case.name);
        }
    }
}

/// `copy` as it reads back from its stored body.
fn stored(copy: &WhirlpoolSnapshot) -> WhirlpoolSnapshot {
    body::decode(body::StoredPool {
        market: copy.market.clone(),
        version: copy.version,
        received: copy.received,
        base_decimals: copy.base_decimals,
        quote_decimals: copy.quote_decimals,
        kind: body::KIND,
        body: &body::encode(copy),
    })
    .unwrap()
}

#[test]
fn a_copy_read_back_from_its_body_gives_equal_quotes() {
    for mut case in orca_cases() {
        // What the body leaves out, set in the original: the quotes agree
        // only if they read none of it.
        case.pool.fee_growth_global_a = 5;
        case.pool.fee_growth_global_b = 6;
        case.pool.protocol_fee_owed_a = 7;
        case.pool.reward_last_updated_timestamp = 8;
        case.pool.reward_infos[0].growth_global_x64 = 9;
        for part in &mut case.arrays {
            let ArrayState::Present(array) = &mut part.held.state else {
                continue;
            };
            for tick in &mut Arc::make_mut(array).ticks {
                if tick.initialized {
                    tick.liquidity_gross = 10;
                    tick.fee_growth_outside_a = 11;
                    tick.fee_growth_outside_b = 12;
                    tick.reward_growths_outside = [13; 3];
                }
            }
        }
        // The lowest array absent and the highest pending in one more copy,
        // which also carries both transfer fees.
        let mut arrays = case.arrays.clone();
        for (at, state) in [(0, ArrayState::Absent), (4, ArrayState::Pending)] {
            let part = arrays.get_mut(at).unwrap();
            part.held.state = state;
            part.pool = None;
        }
        for base_is_a in [true, false] {
            let whole = snapshot(
                case.pool.clone(),
                case.arrays.clone(),
                case.oracle,
                base_is_a,
            );
            let mut partial = snapshot(case.pool.clone(), arrays.clone(), case.oracle, base_is_a);
            partial.transfer_fee_a = Some(TransferFee::new_with_max(100, 5_000));
            partial.transfer_fee_b = Some(TransferFee::new(250));
            for (name, copy) in [("whole", whole), ("partial", partial)] {
                let back = stored(&copy);
                let mut answered = 0;
                for side in [Side::SellBase, Side::BuyBase] {
                    for amount in [
                        Specified::ExactIn(Amount(u128::from(case.amount))),
                        Specified::ExactOut(Amount(u128::from(case.amount))),
                    ] {
                        let req = request(side, amount);
                        let quote = copy.quote_at(&req, &costs(), NOW);
                        assert_eq!(
                            back.quote_at(&req, &costs(), NOW),
                            quote,
                            "{} {name} base_is_a {base_is_a} {req:?}",
                            case.name
                        );
                        answered += usize::from(quote.is_ok());
                    }
                }
                // Equal refusals alone cannot pass: each copy answers at
                // least half of its four requests.
                assert!(
                    answered >= 2,
                    "{} {name} base_is_a {base_is_a}: {answered} quotes",
                    case.name
                );
            }
        }
    }
}

#[test]
fn the_stated_token_is_chosen_for_each_side_and_mode() {
    let amount = Amount(1);
    // (side, amount, the stated token is the base)
    let rows = [
        (Side::SellBase, Specified::ExactIn(amount), true),
        (Side::BuyBase, Specified::ExactIn(amount), false),
        (Side::SellBase, Specified::ExactOut(amount), false),
        (Side::BuyBase, Specified::ExactOut(amount), true),
    ];
    for (side, amount, states_base) in rows {
        let req = request(side, amount);
        assert_eq!(specified_token_a(&req, true), states_base, "{req:?}");
        assert_eq!(specified_token_a(&req, false), !states_base, "{req:?}");
    }
}

#[test]
fn each_side_and_mode_calls_the_crate_its_way() {
    // On Orca's ample pool, selling one token for the other: an exact
    // input gives 996 for 1,000, an exact output takes 1,005 for 1,000.
    for base_is_a in [true, false] {
        let copy = snapshot(orca_pool(true), orca_arrays(), None, base_is_a);
        let amount = Amount(1000);
        for side in [Side::SellBase, Side::BuyBase] {
            let exact_in = copy
                .quote_at(&request(side, Specified::ExactIn(amount)), &costs(), NOW)
                .unwrap();
            assert_eq!(
                (exact_in.amount_in, exact_in.amount_out),
                (amount, Amount(996))
            );
            let exact_out = copy
                .quote_at(&request(side, Specified::ExactOut(amount)), &costs(), NOW)
                .unwrap();
            assert_eq!(
                (exact_out.amount_in, exact_out.amount_out),
                (Amount(1005), amount)
            );
        }
    }
}

#[test]
fn each_swap_is_handed_the_arrays_of_its_direction() {
    // With the arrays below 0 not yet read, an A-to-B swap has only the
    // current array, which it leaves at once, so it is refused; a B-to-A
    // swap of 3,000 on the thin pool crosses into the array above 0, so it
    // is answered only when handed the walk upward.
    let mut arrays = orca_arrays();
    for part in &mut arrays {
        if part.held.start < 0 {
            part.held.state = ArrayState::Pending;
        }
    }
    let amount = Amount(3000);
    for base_is_a in [true, false] {
        let copy = snapshot(orca_pool(false), arrays.clone(), None, base_is_a);
        for side in [Side::SellBase, Side::BuyBase] {
            // The taker gives the base on a sell, so gives A exactly when a
            // sell meets a base that is A.
            let a_to_b = (side == Side::SellBase) == base_is_a;
            for specified in [Specified::ExactIn(amount), Specified::ExactOut(amount)] {
                let req = request(side, specified);
                let answer = copy.quote_at(&req, &costs(), NOW);
                if a_to_b {
                    assert_eq!(
                        answer,
                        Err(QuoteError::Unsupported(
                            "the size is past the held tick arrays' reach"
                        )),
                        "{req:?} base_is_a {base_is_a}"
                    );
                } else {
                    assert!(answer.is_ok(), "{req:?} base_is_a {base_is_a}: {answer:?}");
                }
            }
        }
    }
}

#[test]
fn an_answer_carries_the_venue_fee_and_the_chain_costs() {
    let copy = snapshot(orca_pool(true), orca_arrays(), None, true);
    let req = request(Side::SellBase, Specified::ExactIn(Amount(1000)));
    let answer = copy.quote_at(&req, &costs(), NOW).unwrap();
    assert_eq!(answer.market, market());
    assert_eq!(answer.version, copy.version());
    assert_eq!(answer.fill, Fill::Full);
    assert_eq!(
        answer.venue_fee,
        FeeCharge {
            amount: Amount(3),
            of: FeeSide::Input,
            rate: FeeRate::from_millionths(3000).unwrap(),
            source: FeeSource::Venue,
            observed: copy.received(),
        }
    );
    assert_eq!(answer.costs, Costs::NONE);
    assert_eq!(answer.steps, 0);
}

#[test]
fn a_zero_amount_is_refused_first() {
    let mut arrays = orca_arrays();
    for part in &mut arrays {
        part.held.state = ArrayState::Pending;
    }
    let copy = snapshot(orca_pool(true), arrays, None, true);
    let req = request(Side::SellBase, Specified::ExactOut(Amount::ZERO));
    let blank = CostState::new(Arc::default(), Arc::default());
    assert_eq!(
        copy.quote_at(&req, &blank, NOW),
        Err(QuoteError::ZeroAmount)
    );
}

#[test]
fn no_chain_cost_comes_before_the_pools_refusals() {
    let mut arrays = orca_empty_arrays(None);
    for part in &mut arrays {
        part.held.state = ArrayState::Pending;
    }
    let not_yet = Some(orca_oracle(NOW + 1, NOW, NOW, 0, 0));
    let copy = snapshot(orca_adaptive_pool(1_000_000), arrays, not_yet, true);
    let req = request(Side::SellBase, Specified::ExactIn(Amount(u128::MAX)));
    let blank = CostState::new(Arc::default(), Arc::default());
    assert_eq!(
        copy.quote_at(&req, &blank, NOW),
        Err(QuoteError::ChainCostUnknown)
    );
}

#[test]
fn a_pool_that_does_not_trade_yet_is_refused() {
    let oracle = Some(orca_oracle(NOW, NOW, NOW, 0, 0));
    let copy = snapshot(
        orca_adaptive_pool(1_000_000),
        orca_empty_arrays(None),
        oracle,
        true,
    );
    let req = request(Side::SellBase, Specified::ExactIn(Amount(u128::MAX)));
    assert_eq!(
        copy.quote_at(&req, &costs(), NOW - 1),
        Err(QuoteError::Unsupported("the pool does not trade yet"))
    );
    let small = request(Side::SellBase, Specified::ExactIn(Amount(150_000)));
    assert!(copy.quote_at(&small, &costs(), NOW).is_ok());
}

#[test]
fn no_array_to_hand_over_comes_before_an_amount_past_64_bits() {
    let mut arrays = orca_arrays();
    for part in &mut arrays {
        if part.held.start == 0 {
            part.held.state = ArrayState::Pending;
        }
    }
    let copy = snapshot(orca_pool(true), arrays, None, true);
    let req = request(Side::SellBase, Specified::ExactIn(Amount(u128::MAX)));
    assert_eq!(
        copy.quote_at(&req, &costs(), NOW),
        Err(QuoteError::Unsupported("no tick array to hand over"))
    );
}

#[test]
fn an_amount_past_64_bits_overflows() {
    let copy = snapshot(orca_pool(true), orca_arrays(), None, true);
    let past = Amount(u128::from(u64::MAX) + 1);
    for amount in [Specified::ExactIn(past), Specified::ExactOut(past)] {
        let req = request(Side::BuyBase, amount);
        assert_eq!(
            copy.quote_at(&req, &costs(), NOW),
            Err(QuoteError::Overflow)
        );
    }
}

#[test]
fn a_size_past_the_held_arrays_is_refused_not_partly_filled() {
    // The base is token A: a sell swaps A to B, walking off the bottom of
    // the handed arrays; a buy swaps B to A, walking off the top.
    let copy = snapshot(orca_pool(false), orca_arrays(), None, true);
    let big = Amount(1_000_000);
    for (side, amount) in [
        (Side::SellBase, Specified::ExactIn(big)),
        (Side::SellBase, Specified::ExactOut(big)),
        (Side::BuyBase, Specified::ExactIn(big)),
        (Side::BuyBase, Specified::ExactOut(big)),
    ] {
        let req = request(side, amount);
        assert_eq!(
            copy.quote_at(&req, &costs(), NOW),
            Err(QuoteError::Unsupported(
                "the size is past the held tick arrays' reach"
            )),
            "{amount:?}"
        );
    }
}

#[test]
fn an_output_rounded_to_nothing_is_refused() {
    let copy = snapshot(orca_pool(true), orca_arrays(), None, true);
    let req = request(Side::SellBase, Specified::ExactIn(Amount(1)));
    assert_eq!(
        copy.quote_at(&req, &costs(), NOW),
        Err(QuoteError::Unsupported("the swap rounds to nothing"))
    );
}

#[test]
fn any_other_crate_error_is_the_model_in_the_crates_word() {
    assert_eq!(
        crate_error("Invalid transfer fee"),
        QuoteError::Model("orca core: Invalid transfer fee".to_owned())
    );
    // A transfer fee past 100%, which the crate refuses.
    let past_whole = FeeStep {
        epoch: 0,
        rate_bps: 20_000,
        cap: u64::MAX,
    };
    let fees = MintFees {
        older: past_whole,
        newer: past_whole,
    };
    let mut copy = snapshot(orca_pool(true), orca_arrays(), None, true);
    copy.transfer_fee_a = fee_in(Some(fees), 700);
    let req = request(Side::SellBase, Specified::ExactIn(Amount(1000)));
    assert_eq!(
        copy.quote_at(&req, &costs(), NOW),
        Err(QuoteError::Model(
            "orca core: Invalid transfer fee".to_owned()
        ))
    );
}

#[test]
fn the_quote_time_is_the_chains_time_plus_whole_seconds_since_the_read() {
    let copy = snapshot(orca_pool(true), orca_arrays(), None, true);
    let rows = [
        (0, NOW),
        (READ - 1, NOW),
        (READ, NOW),
        (READ + 999_999, NOW),
        (READ + 1_000_000, NOW + 1),
        (READ + 2_500_000, NOW + 2),
    ];
    for (now, time) in rows {
        assert_eq!(copy.quote_time(UnixMicros(now)), Some(time), "{now}");
    }
}

#[test]
fn the_trait_quotes_at_the_quote_time() {
    let oracle = Some(orca_oracle(NOW + 1, NOW, NOW, 0, 0));
    let copy = snapshot(
        orca_adaptive_pool(1_000_000),
        orca_empty_arrays(None),
        oracle,
        true,
    );
    let mut req = request(Side::SellBase, Specified::ExactIn(Amount(150_000)));
    req.now = UnixMicros(READ + 999_999);
    assert_eq!(
        Quote::quote(&copy, &req, &costs()),
        Err(QuoteError::Unsupported("the pool does not trade yet"))
    );
    req.now = UnixMicros(READ + 1_000_000);
    assert_eq!(
        Quote::quote(&copy, &req, &costs()),
        copy.quote_at(&req, &costs(), NOW + 1)
    );
    assert!(Quote::quote(&copy, &req, &costs()).is_ok());
}

#[test]
fn a_chain_time_before_the_epoch_is_refused() {
    let mut copy = snapshot(orca_pool(true), orca_arrays(), None, true);
    copy.chain_time = -1;
    assert_eq!(copy.quote_time(UnixMicros(READ)), None);
    let req = request(Side::SellBase, Specified::ExactIn(Amount(1000)));
    assert_eq!(
        Quote::quote(&copy, &req, &costs()),
        Err(QuoteError::Unsupported("the chain's time is out of range"))
    );
}

#[test]
fn the_same_inputs_give_equal_answers() {
    let copy = snapshot(
        orca_adaptive_pool(1_000_000),
        orca_empty_arrays(None),
        Some(orca_oracle(NOW, NOW, NOW, 0, 0)),
        false,
    );
    let again = copy.clone();
    for side in [Side::SellBase, Side::BuyBase] {
        for amount in [
            Specified::ExactIn(Amount(150_000)),
            Specified::ExactOut(Amount(100_000)),
        ] {
            let req = request(side, amount);
            let first = Quote::quote(&copy, &req, &costs());
            assert!(first.is_ok(), "{req:?}");
            assert_eq!(first, Quote::quote(&copy, &req, &costs()));
            assert_eq!(first, Quote::quote(&again, &req, &costs()));
        }
    }
}
