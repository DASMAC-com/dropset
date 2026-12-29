//! The tick arrays a pool's copy holds, and the ones handed to the core
//! crate for a quote.
//!
//! An array spans 88 ticks spaced by the pool's tick spacing, so its width
//! in tick indexes is 88 times the spacing; the current array is the one
//! holding the current tick, its start computed by the core crate's own
//! function. The held set is six arrays: the current one, two below and
//! three above, less any start the program would refuse. A swap A to B
//! walks the current array and two below; B to A walks the current and
//! two above, or the three above the current one when the current tick
//! sits within one tick spacing of the current array's end (the shift).
//!
//! Everything here is plain values: the adapter asks for the arrays a
//! move leaves `Pending` and lands each read with `HeldSet::land`.

use std::sync::Arc;

use orca_whirlpools_core::{
    get_tick_array_start_tick_index, TickArrayFacade, TickArrays, TickFacade, MAX_TICK_INDEX,
    MIN_TICK_INDEX, TICK_ARRAY_SIZE,
};

use super::accounts::LOWEST_CURRENT_TICK;

/// The ticks in one array, as a tick-index factor.
const TICKS_PER_ARRAY: i32 = 88;

const _: () = assert!(TICK_ARRAY_SIZE == 88);

/// The arrays held below the current one.
const BELOW: i32 = 2;

/// The arrays held above the current one.
const ABOVE: i32 = 3;

/// What the copy knows of one held array.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ArrayState {
    /// Read and decoded.
    Present(Arc<TickArrayFacade>),
    /// Read, and the address holds no account. Quoted as 88 unused ticks,
    /// which is how the program treats an array that is supplied but does
    /// not exist.
    Absent,
    /// Asked for and not yet read.
    Pending,
}

/// One held array: its start index and what the copy knows of it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HeldArray {
    /// The array's first tick index.
    pub start: i32,
    /// Whether it has been read, and what was there.
    pub state: ArrayState,
}

/// The width of one array in tick indexes: 88 times the tick spacing.
/// `None` for a spacing of zero, which holds no array.
fn width(tick_spacing: u16) -> Option<i32> {
    if tick_spacing == 0 {
        return None;
    }
    i32::from(tick_spacing).checked_mul(TICKS_PER_ARRAY)
}

/// The start of the array holding `tick`, by the core crate's own
/// function. `None` for a spacing of zero, or a tick outside the range a
/// pool's current tick can hold, where the crate's math could overflow.
fn start_of(tick: i32, tick_spacing: u16) -> Option<i32> {
    if tick_spacing == 0 || !(LOWEST_CURRENT_TICK..=MAX_TICK_INDEX).contains(&tick) {
        return None;
    }
    Some(get_tick_array_start_tick_index(tick, tick_spacing))
}

/// Whether the program would take `start` as an array's start: a multiple
/// of the width whose array does not lie wholly outside the tick bounds.
fn holdable(start: i32, width: i32) -> bool {
    let multiple = start.checked_rem(width) == Some(0);
    let end = start.checked_add(width).and_then(|end| end.checked_sub(1));
    multiple && start <= MAX_TICK_INDEX && end.is_some_and(|end| end >= MIN_TICK_INDEX)
}

/// The start `offset` arrays from `start`, when the program would take it.
fn step(start: i32, width: i32, offset: i32) -> Option<i32> {
    let next = width
        .checked_mul(offset)
        .and_then(|delta| start.checked_add(delta))?;
    holdable(next, width).then_some(next)
}

/// The starts held for a pool whose current tick is `tick`, ascending: the
/// current array, two below and three above, less any start the program
/// would refuse. `None` where `start_of` is.
fn held_starts(tick: i32, tick_spacing: u16) -> Option<Vec<i32>> {
    let width = width(tick_spacing)?;
    let current = start_of(tick, tick_spacing)?;
    Some(
        (BELOW.checked_neg()?..=ABOVE)
            .filter_map(|offset| step(current, width, offset))
            .collect(),
    )
}

/// Whether a B to A swap from `tick` is in the shift: `tick + tick_spacing`
/// reaches the next array, so the program walks the three arrays above the
/// current one.
pub fn shifted(tick: i32, tick_spacing: u16) -> Option<bool> {
    let next = start_of(tick, tick_spacing)?.checked_add(width(tick_spacing)?)?;
    Some(tick.checked_add(i32::from(tick_spacing))? >= next)
}

/// The starts of the program's own arrays for a swap from `tick`, in its
/// order: three from the current array, down for A to B and up for B to A,
/// or in the shift the three above the current one. Fewer where the program
/// would refuse a start.
pub fn program_starts(tick: i32, tick_spacing: u16, a_to_b: bool) -> Option<Vec<i32>> {
    let width = width(tick_spacing)?;
    let current = start_of(tick, tick_spacing)?;
    let offsets = match (a_to_b, shifted(tick, tick_spacing)?) {
        (true, _) => [0, -1, -2],
        (false, false) => [0, 1, 2],
        (false, true) => [1, 2, 3],
    };
    Some(
        offsets
            .into_iter()
            .map_while(|offset| step(current, width, offset))
            .collect(),
    )
}

/// The starts handed to the crate for a swap from `tick`: the program's
/// (`program_starts`), with the current array put before them in the shift.
/// It has no usable tick left above the price there, so the crate reaches
/// exactly as far as the program.
fn walk_starts(tick: i32, tick_spacing: u16, a_to_b: bool) -> Option<Vec<i32>> {
    let mut starts = program_starts(tick, tick_spacing, a_to_b)?;
    if !a_to_b && shifted(tick, tick_spacing)? {
        starts.insert(0, start_of(tick, tick_spacing)?);
    }
    Some(starts)
}

/// An absent array as the program quotes it: 88 unused ticks.
fn unused(start: i32) -> TickArrayFacade {
    TickArrayFacade {
        start_tick_index: start,
        ticks: [TickFacade::default(); TICK_ARRAY_SIZE],
    }
}

/// The crate's form of a handed sequence, one to four arrays.
fn tick_arrays(arrays: &[TickArrayFacade]) -> Option<TickArrays> {
    match *arrays {
        [a] => Some(TickArrays::One(a)),
        [a, b] => Some(TickArrays::Two(a, b)),
        [a, b, c] => Some(TickArrays::Three(a, b, c)),
        [a, b, c, d] => Some(TickArrays::Four(a, b, c, d)),
        _ => None,
    }
}

/// The arrays handed to the crate for a swap from `tick` in the direction
/// `a_to_b`, from `arrays`: the program's walk (`walk_starts`), stopped
/// before the first array that is `Pending` or not in `arrays`. An
/// `Absent` array is handed as 88 unused ticks. `None` when nothing can
/// be handed, the current array itself not yet read.
pub fn handed(
    arrays: &[HeldArray],
    tick: i32,
    tick_spacing: u16,
    a_to_b: bool,
) -> Option<TickArrays> {
    let facades: Vec<TickArrayFacade> = walk_starts(tick, tick_spacing, a_to_b)?
        .into_iter()
        .map_while(|start| {
            let held = arrays.iter().find(|held| held.start == start)?;
            match &held.state {
                ArrayState::Present(array) => Some(**array),
                ArrayState::Absent => Some(unused(start)),
                ArrayState::Pending => None,
            }
        })
        .collect();
    tick_arrays(&facades)
}

/// The arrays a pool's copy holds, ascending by start, for the current
/// array the set was last moved to.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HeldSet {
    tick_spacing: u16,
    current: i32,
    arrays: Vec<HeldArray>,
}

impl HeldSet {
    /// The set for a pool whose current tick is `tick`, every array
    /// `Pending`. `None` where `start_of` is.
    pub fn new(tick: i32, tick_spacing: u16) -> Option<HeldSet> {
        let arrays = held_starts(tick, tick_spacing)?
            .into_iter()
            .map(|start| HeldArray {
                start,
                state: ArrayState::Pending,
            })
            .collect();
        Some(HeldSet {
            tick_spacing,
            current: start_of(tick, tick_spacing)?,
            arrays,
        })
    }

    /// The held arrays, ascending by start.
    pub fn arrays(&self) -> &[HeldArray] {
        &self.arrays
    }

    /// The start of the current array.
    pub fn current(&self) -> i32 {
        self.current
    }

    /// The starts still `Pending`, ascending: the arrays to ask for.
    pub fn pending(&self) -> Vec<i32> {
        self.arrays
            .iter()
            .filter(|held| matches!(held.state, ArrayState::Pending))
            .map(|held| held.start)
            .collect()
    }

    /// Moves the set to the current tick `tick`. When the tick has entered
    /// another array, the new starts are computed, the arrays that left
    /// are dropped, those still held keep their state, and the new ones
    /// are `Pending`; their starts are returned, ascending, to be asked
    /// for. Within the same array nothing changes and none is returned.
    /// `None`, the set unchanged, where `start_of` is.
    pub fn follow(&mut self, tick: i32) -> Option<Vec<i32>> {
        let current = start_of(tick, self.tick_spacing)?;
        if current == self.current {
            return Some(Vec::new());
        }
        let starts = held_starts(tick, self.tick_spacing)?;
        let mut added = Vec::new();
        let arrays = starts
            .into_iter()
            .map(|start| {
                let kept = self.arrays.iter().find(|held| held.start == start);
                kept.cloned().unwrap_or_else(|| {
                    added.push(start);
                    HeldArray {
                        start,
                        state: ArrayState::Pending,
                    }
                })
            })
            .collect();
        self.current = current;
        self.arrays = arrays;
        Some(added)
    }

    /// Lands a read of the array at `start`. Refused, returning `false`
    /// and leaving the set unchanged, when `start` is no longer held (the
    /// set moved while the read was out) or a present array names another
    /// start.
    pub fn land(&mut self, start: i32, state: ArrayState) -> bool {
        if let ArrayState::Present(array) = &state {
            if array.start_tick_index != start {
                return false;
            }
        }
        match self.arrays.iter_mut().find(|held| held.start == start) {
            Some(held) => {
                held.state = state;
                true
            }
            None => false,
        }
    }

    /// The arrays handed to the crate for a swap from `tick` in the
    /// direction `a_to_b`, as `handed` gives them.
    pub fn handed(&self, tick: i32, a_to_b: bool) -> Option<TickArrays> {
        handed(&self.arrays, tick, self.tick_spacing, a_to_b)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A tick spacing of 64: an array is 5,632 ticks wide.
    const SPACING: u16 = 64;
    const WIDTH: i32 = 5_632;

    fn present(start: i32) -> ArrayState {
        let mut array = unused(start);
        array.ticks[0].initialized = true;
        ArrayState::Present(Arc::new(array))
    }

    /// The start indexes of a handed sequence, in the order handed.
    fn handed_starts(arrays: Option<TickArrays>) -> Vec<i32> {
        let Some(arrays) = arrays else {
            return Vec::new();
        };
        let slots: [Option<TickArrayFacade>; 6] = arrays.into();
        slots
            .iter()
            .flatten()
            .map(|array| array.start_tick_index)
            .collect()
    }

    /// A set at `tick` with every held array read and present.
    fn read_set(tick: i32) -> HeldSet {
        let mut set = HeldSet::new(tick, SPACING).unwrap();
        for start in set.pending() {
            assert!(set.land(start, present(start)));
        }
        set
    }

    #[test]
    fn width_is_88_spacings() {
        assert_eq!(width(SPACING), Some(WIDTH));
        assert_eq!(width(1), Some(88));
        assert_eq!(width(u16::MAX), Some(5_767_080));
        assert_eq!(width(0), None);
    }

    #[test]
    fn negative_ticks_start_below() {
        assert_eq!(start_of(0, SPACING), Some(0));
        assert_eq!(start_of(WIDTH - 1, SPACING), Some(0));
        assert_eq!(start_of(-1, SPACING), Some(-WIDTH));
        assert_eq!(start_of(-WIDTH, SPACING), Some(-WIDTH));
        assert_eq!(start_of(-WIDTH - 1, SPACING), Some(-2 * WIDTH));
        assert_eq!(
            held_starts(-1, SPACING),
            Some(vec![-16_896, -11_264, -5_632, 0, 5_632, 11_264])
        );
    }

    #[test]
    fn out_of_range_ticks_are_refused() {
        assert_eq!(start_of(MAX_TICK_INDEX + 1, SPACING), None);
        assert_eq!(start_of(LOWEST_CURRENT_TICK - 1, SPACING), None);
        assert_eq!(start_of(0, 0), None);
        assert_eq!(HeldSet::new(i32::MIN, SPACING), None);
    }

    #[test]
    fn the_low_bound_drops_the_arrays_below() {
        // -443,636 / 5,632 floors to -79: the current array starts at
        // -444,928 and reaches -439,297, so it holds the lowest tick; the
        // one below it ends at -444,929, wholly below the bound.
        assert_eq!(start_of(MIN_TICK_INDEX, SPACING), Some(-444_928));
        assert_eq!(
            held_starts(MIN_TICK_INDEX, SPACING),
            Some(vec![-444_928, -439_296, -433_664, -428_032])
        );
        assert_eq!(
            held_starts(LOWEST_CURRENT_TICK, SPACING),
            held_starts(MIN_TICK_INDEX, SPACING)
        );
        // With a spacing of 1 the lowest array starts at -443,696.
        assert_eq!(
            held_starts(MIN_TICK_INDEX, 1),
            Some(vec![-443_696, -443_608, -443_520, -443_432])
        );
    }

    #[test]
    fn the_high_bound_drops_the_arrays_above() {
        // 443,636 / 5,632 floors to 78: the current array starts at
        // 439,296, and the next would start at 444,928, past the bound.
        assert_eq!(
            held_starts(MAX_TICK_INDEX, SPACING),
            Some(vec![428_032, 433_664, 439_296])
        );
        let set = read_set(MAX_TICK_INDEX);
        assert_eq!(
            handed_starts(set.handed(MAX_TICK_INDEX, false)),
            vec![439_296]
        );
        assert_eq!(
            handed_starts(set.handed(MAX_TICK_INDEX, true)),
            vec![439_296, 433_664, 428_032]
        );
    }

    #[test]
    fn the_shift_is_cut_short_by_the_high_bound() {
        // In the array below the top one, 439,232 + 64 reaches 439,296:
        // the shift walks up, and stops before 444,928, past the bound.
        let set = read_set(439_232);
        assert_eq!(set.current(), 433_664);
        assert_eq!(
            handed_starts(set.handed(439_232, false)),
            vec![433_664, 439_296]
        );
    }

    #[test]
    fn the_walk_low_stops_at_the_bound() {
        let set = read_set(MIN_TICK_INDEX);
        assert_eq!(
            handed_starts(set.handed(MIN_TICK_INDEX, true)),
            vec![-444_928]
        );
    }

    #[test]
    fn a_to_b_walks_the_current_and_two_below() {
        let set = read_set(100);
        assert_eq!(
            handed_starts(set.handed(100, true)),
            vec![0, -5_632, -11_264]
        );
        // No shift A to B, however near the top of the array.
        assert_eq!(
            handed_starts(set.handed(WIDTH - 1, true)),
            vec![0, -5_632, -11_264]
        );
    }

    #[test]
    fn the_shift_on_each_side_of_its_boundary() {
        // Array 0 ends at 5,631: the shift starts where the tick plus one
        // spacing reaches 5,632, at 5,568.
        let set = read_set(0);
        assert_eq!(
            handed_starts(set.handed(5_567, false)),
            vec![0, 5_632, 11_264]
        );
        assert_eq!(
            handed_starts(set.handed(5_568, false)),
            vec![0, 5_632, 11_264, 16_896]
        );
        assert_eq!(
            handed_starts(set.handed(WIDTH - 1, false)),
            vec![0, 5_632, 11_264, 16_896]
        );
    }

    #[test]
    fn the_shift_on_negative_ticks() {
        // Array -5,632 ends at -1: the shift starts at -64.
        let set = read_set(-100);
        assert_eq!(
            handed_starts(set.handed(-65, false)),
            vec![-5_632, 0, 5_632]
        );
        assert_eq!(
            handed_starts(set.handed(-64, false)),
            vec![-5_632, 0, 5_632, 11_264]
        );
    }

    #[test]
    fn the_shift_with_a_spacing_of_one() {
        // Array 0 ends at 87: the shift is on the array's last tick only.
        assert_eq!(walk_starts(86, 1, false), Some(vec![0, 88, 176]));
        assert_eq!(walk_starts(87, 1, false), Some(vec![0, 88, 176, 264]));
    }

    #[test]
    fn a_new_set_is_pending_and_hands_nothing() {
        let set = HeldSet::new(0, SPACING).unwrap();
        assert_eq!(
            set.pending(),
            vec![-11_264, -5_632, 0, 5_632, 11_264, 16_896]
        );
        assert_eq!(set.current(), 0);
        assert!(set.handed(0, true).is_none());
        assert!(set.handed(0, false).is_none());
    }

    #[test]
    fn the_sequence_stops_before_the_first_pending() {
        let mut set = HeldSet::new(0, SPACING).unwrap();
        assert!(set.land(0, present(0)));
        assert!(set.land(11_264, present(11_264)));
        // 5,632 is pending: the walk up stops after the current array,
        // though 11,264 has been read.
        assert_eq!(handed_starts(set.handed(0, false)), vec![0]);
        assert!(set.land(-5_632, present(-5_632)));
        assert_eq!(handed_starts(set.handed(0, true)), vec![0, -5_632]);
    }

    #[test]
    fn an_absent_array_is_88_unused_ticks() {
        let mut set = HeldSet::new(0, SPACING).unwrap();
        assert!(set.land(0, present(0)));
        assert!(set.land(-5_632, ArrayState::Absent));
        let slots: [Option<TickArrayFacade>; 6] = set.handed(0, true).unwrap().into();
        let ArrayState::Present(current) = present(0) else {
            panic!("present");
        };
        assert_eq!(slots[0], Some(*current));
        assert_eq!(slots[1], Some(unused(-5_632)));
        assert!(slots[1]
            .unwrap()
            .ticks
            .iter()
            .all(|tick| *tick == TickFacade::default()));
        assert_eq!(slots[2], None);
    }

    #[test]
    fn landing_refuses_a_start_not_held_or_mismatched() {
        let mut set = HeldSet::new(0, SPACING).unwrap();
        let before = set.clone();
        assert!(!set.land(22_528, present(22_528)));
        assert!(!set.land(0, present(5_632)));
        assert!(!set.land(1, ArrayState::Absent));
        assert_eq!(set, before);
    }

    #[test]
    fn within_the_same_array_the_set_stays() {
        let mut set = read_set(0);
        let before = set.clone();
        assert_eq!(set.follow(WIDTH - 1), Some(Vec::new()));
        assert_eq!(set, before);
    }

    #[test]
    fn the_set_moves_with_the_current_array() {
        let mut set = read_set(0);
        assert_eq!(set.follow(WIDTH), Some(vec![22_528]));
        assert_eq!(set.current(), WIDTH);
        let starts: Vec<i32> = set.arrays().iter().map(|held| held.start).collect();
        assert_eq!(starts, vec![-5_632, 0, 5_632, 11_264, 16_896, 22_528]);
        assert_eq!(set.pending(), vec![22_528]);
        // The kept arrays keep their reads, and the copy keeps quoting.
        assert_eq!(set.arrays()[0].state, present(-5_632));
        assert_eq!(
            handed_starts(set.handed(WIDTH, true)),
            vec![5_632, 0, -5_632]
        );
        assert_eq!(
            handed_starts(set.handed(WIDTH, false)),
            vec![5_632, 11_264, 16_896]
        );
        // A read of the dropped array is refused.
        assert!(!set.land(-11_264, present(-11_264)));
    }

    #[test]
    fn a_jump_leaves_every_array_pending() {
        let mut set = read_set(0);
        let added = set.follow(-10 * WIDTH).unwrap();
        assert_eq!(
            added,
            vec![-67_584, -61_952, -56_320, -50_688, -45_056, -39_424]
        );
        assert_eq!(set.pending(), added);
        assert!(set.handed(-10 * WIDTH, true).is_none());
    }

    #[test]
    fn a_refused_tick_leaves_the_set_unchanged() {
        let mut set = read_set(0);
        let before = set.clone();
        assert_eq!(set.follow(MAX_TICK_INDEX + 1), None);
        assert_eq!(set, before);
    }

    #[test]
    fn every_held_start_is_one_the_program_takes() {
        for spacing in [1, 2, 4, 8, 16, 64, 96, 128, 256, 32_896, u16::MAX] {
            let width = width(spacing).unwrap();
            for tick in [
                LOWEST_CURRENT_TICK,
                MIN_TICK_INDEX,
                -1,
                0,
                1,
                MAX_TICK_INDEX,
            ] {
                let starts = held_starts(tick, spacing).unwrap();
                assert!(starts.contains(&start_of(tick, spacing).unwrap()));
                assert!(starts.windows(2).all(|pair| pair[1] - pair[0] == width));
                assert!(starts.iter().all(|start| holdable(*start, width)));
                assert!(!starts.is_empty() && starts.len() <= 6);
            }
        }
    }
}
