//! The pool's own accounts: the pool, its tick arrays and its oracle, and
//! the addresses the arrays and the oracle are found at.
//!
//! The pool's address is the manifest's; a tick array's and the oracle's
//! are derived by the client crate's helpers under the venue's `program`,
//! since Orca runs two Whirlpool programs on mainnet. The mints' addresses
//! are read from the pool account.

use orca_whirlpools_client::{
    get_oracle_address, get_tick_array_address, Oracle, TickArray, Whirlpool, ORACLE_DISCRIMINATOR,
    WHIRLPOOL_DISCRIMINATOR,
};
use orca_whirlpools_core::{OracleFacade, TickArrayFacade, MAX_TICK_INDEX, MIN_TICK_INDEX};
use solana_pubkey::Pubkey;

use super::{AccountKind, DecodeError, DecodeReason};

/// A decoded tick array: the pool it names, and its ticks in the core
/// crate's form, whichever layout it was stored in.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TickArrayAccount {
    /// The pool the array belongs to.
    pub pool: Pubkey,
    /// The start index and the 88 ticks.
    pub array: TickArrayFacade,
}

/// A decoded oracle: the pool it names, and its adaptive-fee state in the
/// core crate's form.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct OracleAccount {
    /// The pool the oracle belongs to.
    pub pool: Pubkey,
    /// The trade start time and the adaptive fee's constants and state.
    pub oracle: OracleFacade,
}

/// Whether `bytes` open with `discriminator`: `Short` when there are not
/// eight bytes, `Discriminator` when they name another account.
fn opens_with(kind: AccountKind, bytes: &[u8], discriminator: &[u8; 8]) -> Result<(), DecodeError> {
    match bytes.get(..8) {
        None => Err(DecodeError::new(kind, DecodeReason::Short)),
        Some(head) if head == discriminator => Ok(()),
        Some(_) => Err(DecodeError::new(kind, DecodeReason::Discriminator)),
    }
}

fn layout(kind: AccountKind, error: &std::io::Error) -> DecodeError {
    DecodeError::new(kind, DecodeReason::Layout(error.to_string()))
}

/// The lowest current tick a pool can hold: one below the lowest tick
/// index, where a swap down to the lowest price leaves it, as the core
/// crate's own quote does.
pub(super) const LOWEST_CURRENT_TICK: i32 = MIN_TICK_INDEX.saturating_sub(1);

/// Decodes a pool account, the whole of it.
///
/// The client crate's decoder reads the fields without checking the
/// discriminator, so it is checked here first. Two values the core
/// crate's tick-array math cannot take are refused: a tick spacing of
/// zero, which it divides by, and a current tick outside
/// `LOWEST_CURRENT_TICK..=MAX_TICK_INDEX`, which no pool reaches and
/// whose array start, far enough below, overflows.
pub fn pool(bytes: &[u8]) -> Result<Whirlpool, DecodeError> {
    let kind = AccountKind::Pool;
    opens_with(kind, bytes, &WHIRLPOOL_DISCRIMINATOR)?;
    let pool = Whirlpool::from_bytes(bytes).map_err(|e| layout(kind, &e))?;
    if pool.tick_spacing == 0 {
        return Err(DecodeError::new(kind, DecodeReason::ZeroTickSpacing));
    }
    if !(LOWEST_CURRENT_TICK..=MAX_TICK_INDEX).contains(&pool.tick_current_index) {
        return Err(DecodeError::new(kind, DecodeReason::TickOutOfBounds));
    }
    Ok(pool)
}

/// Decodes a tick array in either layout, fixed or dynamic. The client
/// crate's decoder tells the two apart by their discriminators and refuses
/// any other.
pub fn tick_array(bytes: &[u8]) -> Result<TickArrayAccount, DecodeError> {
    let kind = AccountKind::TickArray;
    if bytes.len() < 8 {
        return Err(DecodeError::new(kind, DecodeReason::Short));
    }
    let decoded = TickArray::from_bytes(bytes).map_err(|e| layout(kind, &e))?;
    let pool = match &decoded {
        TickArray::FixedTickArray(array) => array.whirlpool,
        TickArray::DynamicTickArray(array) => array.whirlpool,
    };
    Ok(TickArrayAccount {
        pool,
        array: decoded.into(),
    })
}

/// Decodes a pool's adaptive-fee oracle.
pub fn oracle(bytes: &[u8]) -> Result<OracleAccount, DecodeError> {
    let kind = AccountKind::Oracle;
    opens_with(kind, bytes, &ORACLE_DISCRIMINATOR)?;
    let decoded = Oracle::from_bytes(bytes).map_err(|e| layout(kind, &e))?;
    Ok(OracleAccount {
        pool: decoded.whirlpool,
        oracle: decoded.into(),
    })
}

/// Whether the pool has an adaptive fee, and so an oracle to track: its
/// fee-tier seed differs from its tick spacing.
pub fn has_adaptive_fee(pool: &Whirlpool) -> bool {
    u16::from_le_bytes(pool.fee_tier_index_seed) != pool.tick_spacing
}

/// Whether the manifest's base token is the pool's token A: `Some(true)`
/// when base and quote are the pool's A and B, `Some(false)` when they are
/// its B and A, `None` when the pair is not the pool's.
pub fn base_is_a(pool: &Whirlpool, base: &Pubkey, quote: &Pubkey) -> Option<bool> {
    let (a, b) = (&pool.token_mint_a, &pool.token_mint_b);
    if (a, b) == (base, quote) {
        Some(true)
    } else if (a, b) == (quote, base) {
        Some(false)
    } else {
        None
    }
}

/// The address of the pool's tick array that starts at `start`, under the
/// venue's `program`; `None` when no address can be derived, which the
/// derivation reports for a seed with no off-curve bump.
pub fn tick_array_address(program: &Pubkey, pool: &Pubkey, start: i32) -> Option<Pubkey> {
    get_tick_array_address(pool, start, Some(*program))
        .ok()
        .map(|(address, _)| address)
}

/// The address of the pool's oracle under the venue's `program`, as
/// `tick_array_address` derives it.
pub fn oracle_address(program: &Pubkey, pool: &Pubkey) -> Option<Pubkey> {
    get_oracle_address(pool, Some(*program))
        .ok()
        .map(|(address, _)| address)
}

#[cfg(test)]
#[expect(
    clippy::indexing_slicing,
    clippy::unwrap_used,
    reason = "a test panics to fail"
)]
mod tests {
    use borsh::BorshSerialize;
    use orca_whirlpools_client::{
        AdaptiveFeeConstants, AdaptiveFeeVariables, DynamicTick, DynamicTickArray, DynamicTickData,
        FixedTickArray, Tick, WhirlpoolRewardInfo, DYNAMIC_TICK_ARRAY_DISCRIMINATOR,
        FIXED_TICK_ARRAY_DISCRIMINATOR,
    };
    use rand::prelude::{Rng, SeedableRng, StdRng};

    use super::super::gave_value_or;
    use std::str::FromStr;

    use super::*;

    /// The mutable Whirlpool program.
    const PROGRAM: &str = "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc";
    /// A pool under the mutable program.
    const MUTABLE_POOL: &str = "2kJmUjxWBwL2NGPBV2PiA5hWtmLCqcKY6reQgkrPtaeS";
    /// A pool under the immutable program.
    const IMMUTABLE_POOL: &str = "DcMZ4NEbLkh7aAfy7Q4vPcAWVik6tSwfUf3FHDoRBvTG";

    fn key(text: &str) -> Pubkey {
        Pubkey::from_str(text).unwrap()
    }

    fn bytes(value: &impl BorshSerialize) -> Vec<u8> {
        borsh::to_vec(value).unwrap()
    }

    fn sample_pool() -> Whirlpool {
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
            tick_spacing: 64,
            fee_tier_index_seed: 64u16.to_le_bytes(),
            fee_rate: 3000,
            protocol_fee_rate: 1300,
            liquidity: 1_000_000,
            sqrt_price: 1 << 64,
            tick_current_index: -5_000,
            protocol_fee_owed_a: 0,
            protocol_fee_owed_b: 0,
            token_mint_a: Pubkey::new_from_array([2; 32]),
            token_vault_a: Pubkey::new_from_array([3; 32]),
            fee_growth_global_a: 0,
            token_mint_b: Pubkey::new_from_array([4; 32]),
            token_vault_b: Pubkey::new_from_array([5; 32]),
            fee_growth_global_b: 0,
            reward_last_updated_timestamp: 0,
            reward_infos: [reward.clone(), reward.clone(), reward],
        }
    }

    fn tick(initialized: bool, net: i128) -> Tick {
        Tick {
            initialized,
            liquidity_net: net,
            liquidity_gross: net.unsigned_abs(),
            fee_growth_outside_a: 0,
            fee_growth_outside_b: 0,
            reward_growths_outside: [0; 3],
        }
    }

    fn fixed_array(start: i32) -> FixedTickArray {
        let mut ticks = std::array::from_fn(|_| tick(false, 0));
        ticks[3] = tick(true, 500);
        FixedTickArray {
            discriminator: FIXED_TICK_ARRAY_DISCRIMINATOR,
            start_tick_index: start,
            whirlpool: Pubkey::new_from_array([9; 32]),
            ticks,
        }
    }

    fn dynamic_array(start: i32) -> DynamicTickArray {
        let mut ticks = std::array::from_fn(|_| DynamicTick::Uninitialized);
        ticks[3] = DynamicTick::Initialized(DynamicTickData {
            liquidity_net: 500,
            liquidity_gross: 500,
            fee_growth_outside_a: 0,
            fee_growth_outside_b: 0,
            reward_growths_outside: [0; 3],
        });
        DynamicTickArray {
            discriminator: DYNAMIC_TICK_ARRAY_DISCRIMINATOR,
            start_tick_index: start,
            whirlpool: Pubkey::new_from_array([9; 32]),
            tick_bitmap: 1 << 3,
            ticks,
        }
    }

    fn sample_oracle() -> Oracle {
        Oracle {
            discriminator: ORACLE_DISCRIMINATOR,
            whirlpool: Pubkey::new_from_array([9; 32]),
            trade_enable_timestamp: 1_700_000_000,
            adaptive_fee_constants: AdaptiveFeeConstants {
                filter_period: 30,
                decay_period: 600,
                reduction_factor: 500,
                adaptive_fee_control_factor: 4_000,
                max_volatility_accumulator: 350_000,
                tick_group_size: 64,
                major_swap_threshold_ticks: 64,
                reserved: [0; 16],
            },
            adaptive_fee_variables: AdaptiveFeeVariables {
                last_reference_update_timestamp: 0,
                last_major_swap_timestamp: 0,
                volatility_reference: 0,
                tick_group_index_reference: 0,
                volatility_accumulator: 0,
                reserved: [0; 16],
            },
            reserved: [0; 128],
        }
    }

    #[test]
    fn each_account_decodes() {
        let decoded = pool(&bytes(&sample_pool())).unwrap();
        assert_eq!(decoded, sample_pool());

        // Both layouts give the same ticks.
        let fixed = tick_array(&bytes(&fixed_array(-5_632))).unwrap();
        let dynamic = tick_array(&bytes(&dynamic_array(-5_632))).unwrap();
        assert_eq!(fixed, dynamic);
        assert_eq!(fixed.pool, Pubkey::new_from_array([9; 32]));
        assert_eq!(fixed.array.start_tick_index, -5_632);
        assert!(fixed.array.ticks[3].initialized);
        assert_eq!(fixed.array.ticks[3].liquidity_net, 500);
        assert!(!fixed.array.ticks[4].initialized);

        let decoded = oracle(&bytes(&sample_oracle())).unwrap();
        assert_eq!(decoded.pool, Pubkey::new_from_array([9; 32]));
        assert_eq!(decoded.oracle.adaptive_fee_constants.tick_group_size, 64);
    }

    #[test]
    fn a_pool_with_zero_tick_spacing_is_refused() {
        let mut zero = sample_pool();
        zero.tick_spacing = 0;
        let error = pool(&bytes(&zero)).unwrap_err();
        assert_eq!(error.reason, DecodeReason::ZeroTickSpacing);
    }

    #[test]
    fn the_current_tick_is_held_to_what_a_pool_can_reach() {
        let at = |tick: i32| {
            let mut p = sample_pool();
            p.tick_spacing = 1;
            p.tick_current_index = tick;
            pool(&bytes(&p)).map(|_| ()).map_err(|e| e.reason)
        };
        // One below the lowest tick index, where a swap to the lowest price
        // leaves a pool, and the highest tick index are both reachable.
        assert_eq!(at(MIN_TICK_INDEX - 1), Ok(()));
        assert_eq!(at(MAX_TICK_INDEX), Ok(()));
        // Past either bound is refused, down to the ticks whose array start
        // would overflow the core crate's math.
        for tick in [MIN_TICK_INDEX - 2, MAX_TICK_INDEX + 1, i32::MIN, i32::MAX] {
            assert_eq!(at(tick), Err(DecodeReason::TickOutOfBounds), "{tick}");
        }
    }

    #[test]
    fn short_bytes_are_refused_as_short() {
        for len in [0, 7] {
            let data = vec![0; len];
            assert_eq!(pool(&data).unwrap_err().reason, DecodeReason::Short);
            assert_eq!(tick_array(&data).unwrap_err().reason, DecodeReason::Short);
            assert_eq!(oracle(&data).unwrap_err().reason, DecodeReason::Short);
        }
    }

    #[test]
    fn another_accounts_bytes_are_refused() {
        // A pool's bytes are no oracle and no tick array, and back.
        let as_pool = bytes(&sample_pool());
        assert_eq!(
            oracle(&as_pool).unwrap_err().reason,
            DecodeReason::Discriminator
        );
        assert!(tick_array(&as_pool).is_err());
        let as_oracle = bytes(&sample_oracle());
        assert_eq!(
            pool(&as_oracle).unwrap_err().reason,
            DecodeReason::Discriminator
        );
    }

    /// Whether a decoder refuses the bytes.
    type Refuses = fn(&[u8]) -> bool;

    #[test]
    fn every_cut_is_an_error() {
        let accounts: [(&str, Vec<u8>, Refuses); 4] = [
            ("pool", bytes(&sample_pool()), |b| pool(b).is_err()),
            ("fixed", bytes(&fixed_array(0)), |b| tick_array(b).is_err()),
            ("dynamic", bytes(&dynamic_array(0)), |b| {
                tick_array(b).is_err()
            }),
            ("oracle", bytes(&sample_oracle()), |b| oracle(b).is_err()),
        ];
        for (name, whole, refused) in accounts {
            for len in 0..whole.len() {
                assert!(refused(&whole[..len]), "{name} cut to {len}");
            }
        }
    }

    #[test]
    fn random_bytes_never_panic() {
        // Random bytes, raw and behind each real discriminator so the
        // decoders past the check are reached too. Each must give a value
        // or refuse as its own kind, and a pool it gives has a spacing and a
        // current tick the core crate's tick-array math can take. The
        // lengths: every one up to 64, a stride through the rest, and each
        // account's own length and its neighbors.
        let check = |data: &[u8]| {
            let read = pool(data);
            assert!(gave_value_or(&read, AccountKind::Pool));
            assert!(read.map_or(true, |p| {
                p.tick_spacing != 0
                    && (LOWEST_CURRENT_TICK..=MAX_TICK_INDEX).contains(&p.tick_current_index)
            }));
            assert!(gave_value_or(&tick_array(data), AccountKind::TickArray));
            assert!(gave_value_or(&oracle(data), AccountKind::Oracle));
        };
        let mut rng = StdRng::seed_from_u64(3194);
        let heads = [
            WHIRLPOOL_DISCRIMINATOR,
            ORACLE_DISCRIMINATOR,
            FIXED_TICK_ARRAY_DISCRIMINATOR,
            DYNAMIC_TICK_ARRAY_DISCRIMINATOR,
        ];
        // A dynamic tick is one tag byte, plus 112 bytes of data when it is
        // initialized. The fixture initializes one of its 88, so the longest
        // dynamic array is 87 ticks' data past it.
        let longest_dynamic = bytes(&dynamic_array(0)).len() + 87 * 112;
        let whole = [
            bytes(&sample_pool()).len(),
            bytes(&sample_oracle()).len(),
            bytes(&fixed_array(0)).len(),
            bytes(&dynamic_array(0)).len(),
            longest_dynamic,
        ];
        // A stride prime to the lengths, so the sampled lengths do not
        // fall into step with any account's.
        let stride = 37;
        let mut lengths: Vec<usize> = (0..64)
            .chain((64..longest_dynamic + 64).step_by(stride))
            .collect();
        lengths.extend(whole.iter().flat_map(|n| [n - 1, *n, n + 1]));
        for _ in 0..4 {
            for &len in &lengths {
                let mut data: Vec<u8> = (0..len).map(|_| rng.gen()).collect();
                check(&data);
                for head in &heads {
                    if len >= 8 {
                        data[..8].copy_from_slice(head);
                        check(&data);
                    }
                }
            }
        }
    }

    #[test]
    fn the_adaptive_fee_is_a_seed_that_differs_from_the_spacing() {
        // A seed either side of the spacing is adaptive; only an equal one
        // is not.
        let mut p = sample_pool();
        assert!(!has_adaptive_fee(&p));
        p.fee_tier_index_seed = 1_088u16.to_le_bytes();
        assert!(has_adaptive_fee(&p));
        p.fee_tier_index_seed = 8u16.to_le_bytes();
        assert!(has_adaptive_fee(&p));
    }

    #[test]
    fn base_is_a_reads_the_pairs_order() {
        let p = sample_pool();
        let (a, b, other) = (
            p.token_mint_a,
            p.token_mint_b,
            Pubkey::new_from_array([7; 32]),
        );
        assert_eq!(base_is_a(&p, &a, &b), Some(true));
        assert_eq!(base_is_a(&p, &b, &a), Some(false));
        assert_eq!(base_is_a(&p, &a, &other), None);
        assert_eq!(base_is_a(&p, &a, &a), None);
    }

    #[test]
    fn addresses_are_derived_under_the_given_program() {
        // The client crate's own vectors, one per mainnet program: the
        // address depends on the program, so the manifest's `program`
        // is the one the arrays are looked up under.
        let mutable = key(MUTABLE_POOL);
        assert_eq!(
            tick_array_address(&key(PROGRAM), &mutable, 0),
            Some(key("8PhPzk7n4wU98Z6XCbVtPai2LtXSxYnfjkmgWuoAU8Zy"))
        );
        assert_eq!(
            oracle_address(&key(PROGRAM), &mutable),
            Some(key("821SHenpVGYY7BCXUzNhs8Xi4grG557fqRw4wzgaPQcS"))
        );
        let immutable_program =
            orca_whirlpools_client::WhirlpoolDeployment::mainnet_immutable().id();
        let pool = key(IMMUTABLE_POOL);
        assert_eq!(
            tick_array_address(&immutable_program, &pool, 0),
            Some(key("38qJYa1ZPJHa23wN3Azrt6Pkp7vEiV2Xbxzuz5rdotGh"))
        );
        assert_eq!(
            oracle_address(&immutable_program, &pool),
            Some(key("F7hHjRkVMEGsgEgyF1N9RrQKBPSU5QL1xmKGCYUwBY9M"))
        );
    }
}
