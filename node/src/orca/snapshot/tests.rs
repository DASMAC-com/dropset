use orca_whirlpools_client::{WhirlpoolRewardInfo, WHIRLPOOL_DISCRIMINATOR};
use orca_whirlpools_core::{TickArrayFacade, TickFacade};

use super::super::chain::{FeeStep, TokenProgram};
use super::*;
use crate::model::{Amount, Mark, PoolSnapshot, Side, Snapshot, Specified};

/// The pool's address.
const POOL: Pubkey = Pubkey::new_from_array([9; 32]);
/// The pool's token A.
const MINT_A: Pubkey = Pubkey::new_from_array([2; 32]);
/// The pool's token B.
const MINT_B: Pubkey = Pubkey::new_from_array([4; 32]);
/// The pool's tick spacing, and so a width of 88 × 64 = 5,632.
const SPACING: u16 = 64;
const WIDTH: i32 = 5_632;

/// A pool with no adaptive fee: its fee-tier seed is its tick spacing.
fn pool() -> Whirlpool {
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
        tick_spacing: SPACING,
        fee_tier_index_seed: SPACING.to_le_bytes(),
        fee_rate: 3000,
        protocol_fee_rate: 1300,
        liquidity: 1_000_000,
        sqrt_price: 1 << 64,
        tick_current_index: 100,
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

fn present(start: i32) -> ArrayPart {
    ArrayPart {
        held: HeldArray {
            start,
            state: ArrayState::Present(Arc::new(TickArrayFacade {
                start_tick_index: start,
                ticks: [TickFacade::default(); 88],
            })),
        },
        pool: Some(POOL),
    }
}

fn other(start: i32, state: ArrayState) -> ArrayPart {
    ArrayPart {
        held: HeldArray { start, state },
        pool: None,
    }
}

/// A mint with no transfer fee.
fn plain(address: Pubkey, decimals: u8) -> MintPart {
    MintPart {
        address,
        account: MintAccount {
            decimals,
            program: TokenProgram::Token,
            transfer_fee: None,
        },
    }
}

/// Six arrays around the current one at 0: two below, three above, one
/// of each state; the base is token B, so the pair is turned.
fn parts() -> WhirlpoolParts {
    WhirlpoolParts {
        market: MarketId::parse("orca:SOL-USDC").unwrap(),
        version: StateVersion {
            generation: 0,
            count: 4,
            mark: Mark::Slot(300),
        },
        received: UnixMicros(2_000_000),
        address: POOL,
        pool: pool(),
        arrays: vec![
            present(-2 * WIDTH),
            other(-WIDTH, ArrayState::Absent),
            present(0),
            present(WIDTH),
            other(2 * WIDTH, ArrayState::Pending),
            present(3 * WIDTH),
        ],
        oracle: None,
        base: plain(MINT_B, 9),
        quote: plain(MINT_A, 6),
        clock: ChainClock {
            slot: 299,
            epoch: 700,
            unix_timestamp: 1_700_000_000,
        },
        clock_read: UnixMicros(1_500_000),
    }
}

/// A good pool with `change` made to its parts; the records fixtures take
/// one unchanged.
pub(crate) fn build(
    change: impl FnOnce(&mut WhirlpoolParts),
) -> Result<WhirlpoolSnapshot, SnapshotError> {
    let mut parts = parts();
    change(&mut parts);
    WhirlpoolSnapshot::new(parts)
}

/// A mint whose fee steps from 100 to 250 basis points at epoch 700.
fn with_fee(address: Pubkey) -> MintPart {
    MintPart {
        address,
        account: MintAccount {
            decimals: 6,
            program: TokenProgram::Token2022,
            transfer_fee: Some(MintFees {
                older: FeeStep {
                    epoch: 600,
                    rate_bps: 100,
                    cap: 5_000,
                },
                newer: FeeStep {
                    epoch: 700,
                    rate_bps: 250,
                    cap: 9_000,
                },
            }),
        },
    }
}

#[test]
fn a_good_pool_keeps_every_part() {
    let snapshot = build(|_| {}).unwrap();
    let want = parts();
    assert_eq!(snapshot.market(), &want.market);
    assert_eq!(snapshot.version(), want.version);
    assert_eq!(snapshot.received(), want.received);
    assert_eq!(snapshot.pool(), &want.pool);
    let held: Vec<HeldArray> = want.arrays.into_iter().map(|part| part.held).collect();
    assert_eq!(snapshot.arrays(), held.as_slice());
    assert_eq!(snapshot.oracle(), None);
    assert_eq!(snapshot.transfer_fee_a(), None);
    assert_eq!(snapshot.transfer_fee_b(), None);
    assert_eq!(snapshot.epoch(), 700);
    assert!(!snapshot.base_is_a());
    assert_eq!(snapshot.base_decimals(), 9);
    assert_eq!(snapshot.quote_decimals(), 6);
    assert_eq!(snapshot.chain_time(), 1_700_000_000);
    assert_eq!(snapshot.chain_time_read(), UnixMicros(1_500_000));
}

#[test]
fn a_present_array_naming_another_pool_is_refused() {
    let foreign = build(|parts| {
        if let Some(part) = parts.arrays.get_mut(3) {
            part.pool = Some(Pubkey::new_from_array([7; 32]));
        }
    });
    assert_eq!(foreign.unwrap_err(), SnapshotError::ForeignArray(WIDTH));
    let unnamed = build(|parts| {
        if let Some(part) = parts.arrays.get_mut(0) {
            part.pool = None;
        }
    });
    assert_eq!(
        unnamed.unwrap_err(),
        SnapshotError::ForeignArray(-2 * WIDTH)
    );
}

#[test]
fn arrays_not_evenly_spaced_are_refused() {
    let gap = build(|parts| {
        parts.arrays.remove(3);
    });
    assert_eq!(gap.unwrap_err(), SnapshotError::Uneven);
    let descending = build(|parts| parts.arrays.reverse());
    assert_eq!(descending.unwrap_err(), SnapshotError::Uneven);
    let seven = build(|parts| parts.arrays.push(present(4 * WIDTH)));
    assert_eq!(seven.unwrap_err(), SnapshotError::Uneven);
    let narrower = build(|parts| parts.pool.tick_spacing = 1);
    assert_eq!(narrower.unwrap_err(), SnapshotError::Uneven);
    // A spacing of zero: two arrays at the same start would otherwise pass.
    let zero = build(|parts| {
        parts.pool.tick_spacing = 0;
        parts.arrays = vec![present(0), present(0)];
    });
    assert_eq!(zero.unwrap_err(), SnapshotError::Uneven);
}

#[test]
fn an_oracle_on_a_pool_with_no_adaptive_fee_is_refused() {
    let snapshot = build(|parts| parts.oracle = Some(OracleFacade::default()));
    assert_eq!(snapshot.unwrap_err(), SnapshotError::UnexpectedOracle);
}

#[test]
fn a_missing_oracle_on_a_pool_with_an_adaptive_fee_is_refused() {
    let adaptive =
        |parts: &mut WhirlpoolParts| parts.pool.fee_tier_index_seed = 1_024u16.to_le_bytes();
    assert_eq!(build(adaptive).unwrap_err(), SnapshotError::MissingOracle);
    let held = build(|parts| {
        adaptive(parts);
        parts.oracle = Some(OracleFacade::default());
    });
    assert_eq!(held.unwrap().oracle(), Some(&OracleFacade::default()));
}

#[test]
fn a_mint_pair_not_the_pools_is_refused() {
    let stranger = build(|parts| parts.quote.address = Pubkey::new_from_array([8; 32]));
    assert_eq!(stranger.unwrap_err(), SnapshotError::ForeignMints);
    let twice = build(|parts| parts.quote.address = MINT_B);
    assert_eq!(twice.unwrap_err(), SnapshotError::ForeignMints);
}

#[test]
fn each_transfer_fee_is_chosen_for_the_clocks_epoch() {
    let newer = build(|parts| parts.quote = with_fee(MINT_A)).unwrap();
    let fee = TransferFee {
        fee_bps: 250,
        max_fee: 9_000,
    };
    assert_eq!(newer.transfer_fee_a(), Some(fee));
    assert_eq!(newer.transfer_fee_b(), None);
    let older = build(|parts| {
        parts.base = with_fee(MINT_B);
        parts.clock.epoch = 699;
    })
    .unwrap();
    let fee = TransferFee {
        fee_bps: 100,
        max_fee: 5_000,
    };
    assert_eq!(older.transfer_fee_a(), None);
    assert_eq!(older.transfer_fee_b(), Some(fee));
}

#[test]
fn a_base_that_is_token_a_keeps_its_fee_on_a() {
    let snapshot = build(|parts| {
        parts.base = with_fee(MINT_A);
        parts.quote = plain(MINT_B, 9);
    })
    .unwrap();
    assert!(snapshot.base_is_a());
    let fee = TransferFee {
        fee_bps: 250,
        max_fee: 9_000,
    };
    assert_eq!(snapshot.transfer_fee_a(), Some(fee));
    assert_eq!(snapshot.transfer_fee_b(), None);
    assert_eq!(snapshot.base_decimals(), 6);
    assert_eq!(snapshot.quote_decimals(), 9);
}

#[test]
fn a_built_snapshot_does_not_change_and_shares_its_arrays() {
    let first = build(|_| {}).unwrap();
    let before = first.clone();
    // An update that moves only the pool account builds a new copy from
    // the same arrays.
    let mut parts = parts();
    parts.arrays = first
        .arrays()
        .iter()
        .map(|held| ArrayPart {
            held: held.clone(),
            pool: matches!(held.state, ArrayState::Present(_)).then_some(POOL),
        })
        .collect();
    parts.pool.tick_current_index = 200;
    parts.version.count = 5;
    let second = WhirlpoolSnapshot::new(parts).unwrap();
    assert_eq!(first.pool(), before.pool());
    assert_eq!(first.version(), before.version());
    assert_eq!(first.arrays(), before.arrays());
    assert_eq!(second.pool().tick_current_index, 200);
    for (old, new) in first.arrays().iter().zip(second.arrays()) {
        if let (ArrayState::Present(old), ArrayState::Present(new)) = (&old.state, &new.state) {
            assert!(Arc::ptr_eq(old, new));
        }
    }
}

#[test]
fn venue_time_is_the_chains_time() {
    let snapshot = build(|_| {}).unwrap();
    assert_eq!(
        WhirlpoolSnapshot::venue_time(&snapshot),
        Some(UnixMicros(1_700_000_000_000_000))
    );
    let held = Snapshot::Pool(Arc::new(PoolSnapshot::Whirlpool(snapshot)));
    assert_eq!(
        Quote::venue_time(&held),
        Some(UnixMicros(1_700_000_000_000_000))
    );
    let before = build(|parts| parts.clock.unix_timestamp = -1).unwrap();
    assert_eq!(WhirlpoolSnapshot::venue_time(&before), None);
    let past = build(|parts| parts.clock.unix_timestamp = i64::MAX).unwrap();
    assert_eq!(WhirlpoolSnapshot::venue_time(&past), None);
}

#[test]
fn the_newer_transfer_fee_starts_at_its_epoch() {
    let fees = with_fee(MINT_A).account.transfer_fee.unwrap();
    let older = Some(TransferFee {
        fee_bps: 100,
        max_fee: 5_000,
    });
    let newer = Some(TransferFee {
        fee_bps: 250,
        max_fee: 9_000,
    });
    assert_eq!(fee_in(Some(fees), 0), older);
    assert_eq!(fee_in(Some(fees), 699), older);
    assert_eq!(fee_in(Some(fees), 700), newer);
    assert_eq!(fee_in(Some(fees), u64::MAX), newer);
    assert_eq!(fee_in(None, 700), None);
}

#[test]
fn a_pool_through_the_snapshot_quotes_as_the_pool() {
    let pool = build(|_| {}).unwrap();
    let held = Snapshot::Pool(Arc::new(PoolSnapshot::Whirlpool(pool.clone())));
    let req = QuoteRequest {
        side: Side::SellBase,
        amount: Specified::ExactIn(Amount(1_000)),
        now: UnixMicros(2_000_000),
    };
    let costs = CostState::new(Arc::default(), Arc::default());
    assert_eq!(held.quote(&req, &costs), Err(QuoteError::ChainCostUnknown));
    assert_eq!(held.quote(&req, &costs), pool.quote(&req, &costs));
    assert_eq!(Quote::market(&held), &parts().market);
    assert_eq!(*Quote::version(&held), parts().version);
    assert_eq!(Quote::received(&held), parts().received);
}
