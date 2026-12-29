//! The sizes a capture asks the chain to swap. They are chosen from the
//! pool's own ticks, so some cross none, some one and some several; the
//! chain's answer, never this arithmetic, is what a fixture records.

use std::collections::BTreeSet;

use orca_whirlpools_client::Whirlpool;
use orca_whirlpools_core::{
    tick_index_to_sqrt_price, try_get_amount_delta_a, try_get_amount_delta_b, TickArrayFacade,
    MAX_TICK_INDEX, MIN_TICK_INDEX, TICK_ARRAY_SIZE,
};

/// How many sizes one direction is given: more than the twelve a fixture
/// needs, so a few may be dropped.
const SIZES: usize = 15;

/// One millionth, the unit of a pool's fee rate.
const MILLION: u128 = 1_000_000;

/// The way ahead of a swap in one direction.
#[derive(Debug, PartialEq, Eq)]
pub struct Depth {
    /// Each initialized tick in the order crossed, with the input, before
    /// fees, that brings the price to it.
    pub ticks: Vec<(i32, u64)>,
    /// The input, before fees, that brings the price to the arrays' end.
    pub reach: u64,
}

impl Depth {
    /// How many initialized ticks a swap ending at `end` crossed.
    pub fn crossed(&self, a_to_b: bool, end: i32) -> usize {
        self.ticks
            .iter()
            .filter(|(tick, _)| if a_to_b { *tick > end } else { *tick <= end })
            .count()
    }
}

/// The depth of `pool` over `walk`, the program's arrays in its order.
/// `None` when a figure does not fit.
pub fn depth(pool: &Whirlpool, walk: &[TickArrayFacade], a_to_b: bool) -> Option<Depth> {
    let current = pool.tick_current_index;
    let mut ahead: Vec<(i32, i128)> = walk
        .iter()
        .flat_map(|array| {
            (array.start_tick_index..)
                .step_by(usize::from(pool.tick_spacing))
                .zip(array.ticks)
        })
        .filter(|(index, tick)| tick.initialized && (*index <= current) == a_to_b)
        .map(|(index, tick)| (index, tick.liquidity_net))
        .collect();
    ahead.sort_unstable_by_key(|(index, _)| if a_to_b { -*index } else { *index });
    let last = walk.last()?.start_tick_index;
    let end = if a_to_b {
        last.max(MIN_TICK_INDEX)
    } else {
        let ticks = i32::try_from(TICK_ARRAY_SIZE).ok()?;
        let width = i32::from(pool.tick_spacing).checked_mul(ticks)?;
        last.checked_add(width)?.min(MAX_TICK_INDEX)
    };

    let mut price = pool.sqrt_price;
    let mut liquidity = pool.liquidity;
    let mut input = 0_u64;
    let mut reach = |liquidity: u128, tick: i32| {
        let target = tick_index_to_sqrt_price(tick);
        let step = if a_to_b {
            try_get_amount_delta_a(price, target, liquidity, true)
        } else {
            try_get_amount_delta_b(price, target, liquidity, true)
        };
        price = target;
        input = input.checked_add(step.ok()?)?;
        Some(input)
    };
    let mut ticks = Vec::new();
    for (index, net) in ahead {
        ticks.push((index, reach(liquidity, index)?));
        let change = if a_to_b { net.checked_neg()? } else { net };
        liquidity = liquidity.checked_add_signed(change)?;
    }
    let reach = reach(liquidity, end)?;
    Some(Depth { ticks, reach })
}

/// The exact-input sizes for `depth`, ascending, and three past its reach
/// at the pool's own `fee_rate`, in millionths: an adaptive fee, which goes
/// up to 10%, moves the reach out, so it may fill the first two. `None` when nothing can be
/// swapped in this direction, or a figure does not fit.
pub fn sizes(depth: &Depth, fee_rate: u16) -> Option<(Vec<u64>, [u64; 3])> {
    let rest = MILLION.checked_sub(u128::from(fee_rate))?;
    let gross = |net: u64| {
        let whole = u128::from(net).checked_mul(MILLION)?.div_ceil(rest);
        u64::try_from(whole).ok()
    };
    let reach = gross(depth.reach).filter(|reach| *reach > 0)?;
    let mut marks = depth
        .ticks
        .iter()
        .map(|(_, input)| gross(*input))
        .collect::<Option<Vec<_>>>()?;
    // Ticks with no liquidity between them are reached by the same input.
    marks.dedup();

    let first = marks.first().copied().unwrap_or(reach);
    let mut sizes = BTreeSet::from([first / 1_000, first / 30, first / 2]);
    // Halfway between two ticks: one crossed, then two, then three.
    sizes.extend(
        marks
            .windows(2)
            .take(3)
            .map(|pair| pair[0].midpoint(pair[1])),
    );
    let near = reach / 20 * 19;
    sizes.extend((0..6).map(|power| near >> power));
    sizes.remove(&0);
    for part in 1..=16 {
        if sizes.len() >= SIZES {
            break;
        }
        sizes.insert((reach / 17 * part).max(1));
    }
    let past = |part: u64| reach.checked_add(reach / part)?.checked_add(1);
    let past = [past(20)?, past(10)?, past(4)?];
    Some((sizes.into_iter().collect(), past))
}

#[cfg(test)]
mod tests {
    use orca_whirlpools_core::TickFacade;

    use super::*;
    use crate::orca::captured;

    /// The three arrays ahead of tick 0 at a spacing of one: a position from
    /// -10 to 10, and a thinner one from -20 to 20 around it.
    fn walk(a_to_b: bool) -> Vec<TickArrayFacade> {
        let nets = [(-20, 1_000), (-10, 9_000), (10, -9_000), (20, -1_000)];
        let starts = if a_to_b { [0, -88, -176] } else { [0, 88, 176] };
        starts
            .into_iter()
            .map(|start| {
                let mut ticks = [TickFacade::default(); TICK_ARRAY_SIZE];
                for (index, net) in nets {
                    let place = usize::try_from(index - start).ok();
                    if let Some(tick) = place.and_then(|place| ticks.get_mut(place)) {
                        tick.initialized = true;
                        tick.liquidity_net = net * 1_000_000;
                    }
                }
                TickArrayFacade {
                    start_tick_index: start,
                    ticks,
                }
            })
            .collect()
    }

    /// A captured pool moved to tick 0, with that liquidity.
    fn pool() -> Whirlpool {
        Whirlpool {
            tick_spacing: 1,
            tick_current_index: 0,
            sqrt_price: 1 << 64,
            liquidity: 10_000_000_000,
            ..captured::load("eurc-usdc").pool
        }
    }

    #[test]
    fn the_depth_counts_each_tick_ahead_and_stops_where_liquidity_does() {
        for (a_to_b, near, far) in [(true, -10, -20), (false, 10, 20)] {
            let depth = depth(&pool(), &walk(a_to_b), a_to_b).unwrap();
            let [(first, to_first), (second, to_second)] = depth.ticks[..] else {
                panic!("two ticks ahead: {depth:?}");
            };
            assert_eq!((first, second), (near, far));
            // Ten ticks move the square root of the price by about 0.05%.
            assert!((4_990_000..5_010_000).contains(&to_first), "{to_first}");
            assert!((499_000..502_000).contains(&(to_second - to_first)));
            assert_eq!(depth.reach, to_second, "no liquidity past the last tick");
        }
    }

    #[test]
    fn a_swap_crosses_the_ticks_between_its_two_ends() {
        let down = depth(&pool(), &walk(true), true).unwrap();
        let up = depth(&pool(), &walk(false), false).unwrap();
        assert_eq!([-5, -11, -21].map(|end| down.crossed(true, end)), [0, 1, 2]);
        assert_eq!([9, 10, 20].map(|end| up.crossed(false, end)), [0, 1, 2]);
    }

    #[test]
    fn the_sizes_fall_before_between_and_past_the_ticks() {
        let depth = depth(&pool(), &walk(false), false).unwrap();
        let (sizes, past) = sizes(&depth, 3_000).unwrap();
        assert!(sizes.len() >= 12 && sizes.is_sorted());
        let (first, reach) = (depth.ticks[0].1, depth.reach);
        assert!(sizes.iter().any(|size| *size < first));
        assert!(sizes.iter().any(|size| *size * 997 / 1_000 > first));
        assert!(sizes.iter().all(|size| *size * 997 / 1_000 <= reach));
        assert!(past.is_sorted() && past[0] * 997 / 1_000 > reach);
    }

    #[test]
    fn a_direction_with_no_liquidity_has_no_sizes() {
        let empty = Depth {
            ticks: Vec::new(),
            reach: 0,
        };
        assert_eq!(sizes(&empty, 100), None);
    }
}
