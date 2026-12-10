//! The ordering check every log of a stream passes. Logs carry no
//! sequence number, so a repeat, a step back or a reorg the provider did
//! not flag shows only as a log out of (block number, log index) order.

use alloy_primitives::{Address, B256};

use super::stream::{BlockRef, ChainLog, LogFilter, LostCause};

/// Where the next log of a stream may fall.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Expected {
    /// No log yet: the first is accepted at any position.
    Anywhere,
    /// Strictly after this accepted log; at its block number only with
    /// its hash.
    After {
        number: u64,
        hash: B256,
        log_index: u32,
    },
    /// After removed logs: at this block number or later, with a hash
    /// none of them carried.
    From { number: u64 },
}

/// Checks a stream's logs against its filter and against each other.
#[derive(Clone, Debug)]
pub struct StreamOrder {
    addresses: Vec<Address>,
    expected: Expected,
    /// The blocks of removed logs above the last accepted log. A log of
    /// one of them, not marked removed, is a stale repeat.
    removed: Vec<BlockRef>,
}

impl StreamOrder {
    pub fn new(filter: &LogFilter) -> Self {
        StreamOrder {
            addresses: filter.addresses.clone(),
            expected: Expected::Anywhere,
            removed: Vec::new(),
        }
    }

    /// Accepts `log`, moving the expected position, or names why the
    /// stream must end.
    pub fn check(&mut self, log: &ChainLog, removed: bool) -> Result<(), LostCause> {
        if !self.addresses.contains(&log.address) {
            return Err(LostCause::Invalid);
        }
        let number = log.block.number;
        // A removed log only ever moves the position back. Above the last
        // accepted log any hash is already accepted, so a removed log there
        // leaves the position alone. At or below it, the position moves to
        // the removed log's block: a replaced block in which the pool had
        // no log sends nothing, so a replacing log below that block is
        // refused, a resync rather than a wrong state.
        if removed {
            if !self.removed.contains(&log.block) {
                self.removed.push(log.block);
            }
            self.expected = match self.expected {
                Expected::Anywhere => Expected::Anywhere,
                Expected::From { number: from } => Expected::From {
                    number: from.min(number),
                },
                Expected::After { number: last, .. } if number > last => self.expected,
                Expected::After { .. } => Expected::From { number },
            };
            return Ok(());
        }
        let in_order = match self.expected {
            Expected::Anywhere => true,
            Expected::From { number: from } => number >= from,
            Expected::After {
                number: last,
                hash,
                log_index,
            } => {
                number > last
                    || (number == last && log.block.hash == hash && log.log_index > log_index)
            }
        };
        if !in_order || self.removed.contains(&log.block) {
            return Err(LostCause::OutOfOrder);
        }
        // Below this log the position refuses, and at its number the hash
        // check does; only removed blocks above it are still to refuse.
        self.removed.retain(|block| block.number > number);
        self.expected = Expected::After {
            number,
            hash: log.block.hash,
            log_index: log.log_index,
        };
        Ok(())
    }
}

#[cfg(test)]
#[allow(clippy::unwrap_used, reason = "a test panics to fail")]
mod tests {
    use std::sync::Arc;

    use alloy_primitives::Bytes;

    use super::*;
    use crate::evm::BlockRef;
    use crate::model::UnixMicros;

    const POOL: Address = Address::repeat_byte(0xdd);

    fn log(number: u64, hash: u8, log_index: u32) -> ChainLog {
        ChainLog {
            block: BlockRef {
                number,
                hash: B256::repeat_byte(hash),
            },
            log_index,
            tx_hash: B256::ZERO,
            address: POOL,
            topics: Vec::new(),
            data: Bytes::new(),
            received: UnixMicros(0),
            raw: Arc::from(""),
        }
    }

    fn order() -> StreamOrder {
        StreamOrder::new(&LogFilter::new(vec![POOL], Default::default()).unwrap())
    }

    #[test]
    fn rule_1_a_log_from_another_address_is_invalid() {
        let mut order = order();
        let mut other = log(10, 1, 0);
        other.address = Address::repeat_byte(0xee);
        assert_eq!(order.check(&other, false), Err(LostCause::Invalid));
        assert_eq!(order.check(&other, true), Err(LostCause::Invalid));
    }

    #[test]
    fn rule_2_logs_ascend_strictly() {
        let mut order = order();
        assert_eq!(order.check(&log(10, 1, 4), false), Ok(()));
        assert_eq!(order.check(&log(10, 1, 5), false), Ok(()));
        assert_eq!(order.check(&log(12, 2, 0), false), Ok(()));
        // A repeat, a step back within the block, a step back a block.
        assert_eq!(
            order.clone().check(&log(12, 2, 0), false),
            Err(LostCause::OutOfOrder)
        );
        assert_eq!(
            order.clone().check(&log(11, 3, 9), false),
            Err(LostCause::OutOfOrder)
        );
        // A reorg the provider did not flag: the same number, a new hash.
        assert_eq!(
            order.clone().check(&log(12, 3, 1), false),
            Err(LostCause::OutOfOrder)
        );
        assert_eq!(order.check(&log(12, 2, 1), false), Ok(()));
    }

    #[test]
    fn rule_3_a_removed_log_moves_back_to_its_block() {
        let mut order = order();
        order.check(&log(10, 1, 0), false).unwrap();
        order.check(&log(11, 2, 0), false).unwrap();
        order.check(&log(12, 3, 0), false).unwrap();
        // Removed logs in any order; the lowest block wins.
        assert_eq!(order.check(&log(11, 2, 0), true), Ok(()));
        assert_eq!(order.check(&log(12, 3, 0), true), Ok(()));
        assert_eq!(
            order.clone().check(&log(10, 1, 1), false),
            Err(LostCause::OutOfOrder)
        );
        // The replacing block at 11, with a new hash and any index.
        assert_eq!(order.check(&log(11, 4, 0), false), Ok(()));
        assert_eq!(order.check(&log(11, 4, 1), false), Ok(()));
        assert_eq!(
            order.check(&log(11, 2, 2), false),
            Err(LostCause::OutOfOrder)
        );
    }

    #[test]
    fn rule_3_a_removed_log_never_moves_the_position_forward() {
        let mut order = order();
        order.check(&log(10, 1, 0), false).unwrap();
        // Blocks 11 (no pool log) and 12 replaced: only 12's log is removed.
        assert_eq!(order.check(&log(12, 3, 0), true), Ok(()));
        assert_eq!(
            order.clone().check(&log(10, 1, 0), false),
            Err(LostCause::OutOfOrder)
        );
        assert_eq!(order.check(&log(11, 4, 0), false), Ok(()));
    }

    #[test]
    fn rule_3_a_removed_block_comes_back_only_with_a_new_hash() {
        let mut order = order();
        order.check(&log(11, 2, 0), false).unwrap();
        order.check(&log(12, 3, 0), false).unwrap();
        order.check(&log(12, 3, 0), true).unwrap();
        // A late repeat of the removed log, not marked removed.
        assert_eq!(
            order.clone().check(&log(12, 3, 0), false),
            Err(LostCause::OutOfOrder)
        );
        assert_eq!(
            order.clone().check(&log(12, 3, 1), false),
            Err(LostCause::OutOfOrder)
        );
        // Removed above the last accepted log: still refused.
        let mut above = super::tests::order();
        above.check(&log(11, 2, 0), false).unwrap();
        above.check(&log(13, 4, 0), true).unwrap();
        assert_eq!(
            above.check(&log(13, 4, 0), false),
            Err(LostCause::OutOfOrder)
        );
        // The replacing block is accepted.
        assert_eq!(order.check(&log(12, 5, 0), false), Ok(()));
        assert_eq!(order.check(&log(13, 3, 0), false), Ok(()));
    }

    #[test]
    fn rule_3_a_replacing_log_keeps_refusing_removed_blocks_above_it() {
        let mut order = order();
        order.check(&log(11, 1, 0), false).unwrap();
        order.check(&log(12, 2, 0), false).unwrap();
        order.check(&log(12, 2, 0), true).unwrap();
        order.check(&log(11, 1, 0), true).unwrap();
        // The replacing 11 is accepted; the stale 12 is still refused.
        assert_eq!(order.check(&log(11, 3, 0), false), Ok(()));
        assert_eq!(
            order.clone().check(&log(12, 2, 0), false),
            Err(LostCause::OutOfOrder)
        );
        // Once past 12, the removed set no longer holds it.
        assert_eq!(order.check(&log(13, 4, 0), false), Ok(()));
        assert!(order.removed.is_empty());
    }

    #[test]
    fn rule_4_the_first_log_is_accepted_anywhere() {
        assert_eq!(order().check(&log(u64::MAX, 9, u32::MAX), false), Ok(()));
        assert_eq!(order().check(&log(0, 9, 0), false), Ok(()));
        let mut order = order();
        assert_eq!(order.check(&log(5, 9, 0), true), Ok(()));
        assert_eq!(order.check(&log(4, 8, 0), false), Ok(()));
    }
}
