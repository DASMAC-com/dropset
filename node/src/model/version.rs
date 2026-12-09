//! The label on each copy of a market the node keeps.
//!
//! A label names one copy: which rebuild of the market it belongs to, and
//! how many labels that rebuild had handed out before it. Labels are only
//! comparable inside one rebuild, so neither type here has an ordering;
//! [`StateVersion::newer_than`] is the only comparison.

/// The label on one copy of a market.
///
/// The state store hands the values out; this type only holds them.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct StateVersion {
    /// The number of the rebuild of this market. The first copy in a run of
    /// the node is generation 0.
    pub generation: u32,
    /// How many labels had been handed out in this generation before this
    /// one, from 0.
    pub count: u64,
    /// The venue's own label for the same copy.
    pub mark: Mark,
}

impl StateVersion {
    /// Whether this copy is newer than `other`: `None` when the two belong
    /// to different generations, which cannot be compared, otherwise
    /// whether this one's `count` is the higher.
    pub fn newer_than(&self, other: &StateVersion) -> Option<bool> {
        (self.generation == other.generation).then_some(self.count > other.count)
    }
}

/// The venue's own label for a copy of a market.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Mark {
    /// Coinbase's `sequence_num`.
    Sequence(u64),
    /// The Kraken checksum the node reproduced.
    Checksum(u32),
    /// The highest Solana slot of any account in the copy.
    Slot(u64),
    /// The last EVM log applied.
    Block {
        /// The block's number.
        number: u64,
        /// The block's hash.
        hash: [u8; 32],
        /// The log's index in the block.
        log_index: u32,
    },
}

#[cfg(test)]
mod tests {
    use super::*;

    fn version(generation: u32, count: u64) -> StateVersion {
        StateVersion {
            generation,
            count,
            mark: Mark::Slot(7),
        }
    }

    #[test]
    fn generations_do_not_compare() {
        assert_eq!(version(0, 5).newer_than(&version(1, 0)), None);
        assert_eq!(version(1, 0).newer_than(&version(0, 5)), None);
    }

    #[test]
    fn inside_a_generation_the_count_decides() {
        assert_eq!(version(2, 4).newer_than(&version(2, 3)), Some(true));
        assert_eq!(version(2, 3).newer_than(&version(2, 4)), Some(false));
        assert_eq!(version(2, 3).newer_than(&version(2, 3)), Some(false));
    }

    #[test]
    fn marks_of_different_venues_differ() {
        let marks = [
            Mark::Sequence(1),
            Mark::Checksum(1),
            Mark::Slot(1),
            Mark::Block {
                number: 1,
                hash: [0; 32],
                log_index: 0,
            },
        ];
        for (i, a) in marks.iter().enumerate() {
            for (j, b) in marks.iter().enumerate() {
                assert_eq!(i == j, a == b, "{a:?} against {b:?}");
            }
        }
    }

    // A static check that neither type is ordered: were either to implement
    // `PartialOrd`, both impls below would apply and the call would be
    // ambiguous, failing the build.
    trait AmbiguousIfOrdered<A> {
        fn check() {}
    }
    impl<T: ?Sized> AmbiguousIfOrdered<()> for T {}
    struct Ordered;
    impl<T: ?Sized + PartialOrd> AmbiguousIfOrdered<Ordered> for T {}

    #[test]
    fn neither_type_is_ordered() {
        <StateVersion as AmbiguousIfOrdered<_>>::check();
        <Mark as AmbiguousIfOrdered<_>>::check();
    }
}
