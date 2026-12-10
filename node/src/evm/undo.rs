//! The undo buffer: a market's recent states, one per block in which it
//! changed, so a reorg's removed logs step the market back to the state
//! before the replaced block rather than forcing a resync.

use std::collections::VecDeque;
use std::sync::Arc;

use super::stream::BlockRef;

/// The market's state after the last log applied in `block`.
#[derive(Debug)]
pub struct Entry<S> {
    block: BlockRef,
    log_index: u32,
    state: Arc<S>,
}

impl<S> Entry<S> {
    pub fn block(&self) -> &BlockRef {
        &self.block
    }

    /// The last log applied; `u32::MAX` for the base snapshot, which is
    /// the state after its whole block.
    pub fn log_index(&self) -> u32 {
        self.log_index
    }

    pub fn state(&self) -> &Arc<S> {
        &self.state
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum UndoError {
    /// Neither the newest entry's block nor a later one.
    OutOfOrder,
}

/// The outcome of stepping back past a removed block.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Rollback<S> {
    /// The newest state before the removed block.
    Restored {
        block: BlockRef,
        log_index: u32,
        state: Arc<S>,
    },
    /// No entry at or above the removed block: nothing to undo.
    AlreadyDone,
    /// The entry at the removed block's number has another hash.
    Mismatch,
    /// No state is held from before the removed block.
    TooDeep,
}

/// Entries ascend by block number. `depth` is counted in blocks of the
/// chain, not in entries, and comes from the chain's settings.
#[derive(Debug)]
pub struct UndoBuffer<S> {
    depth: u64,
    entries: VecDeque<Entry<S>>,
}

impl<S> UndoBuffer<S> {
    /// A buffer whose first entry is the snapshot read at `base`.
    pub fn new(depth: u64, base: BlockRef, state: Arc<S>) -> Self {
        let entries = VecDeque::from([Entry {
            block: base,
            log_index: u32::MAX,
            state,
        }]);
        UndoBuffer { depth, entries }
    }

    /// Records the state after a log applied in `block`, then drops the
    /// entries older than `depth` blocks back, keeping the newest of them
    /// as the floor.
    pub fn record(
        &mut self,
        block: &BlockRef,
        log_index: u32,
        state: Arc<S>,
    ) -> Result<(), UndoError> {
        let entry = Entry {
            block: *block,
            log_index,
            state,
        };
        match self.entries.back_mut() {
            Some(newest) if newest.block == *block => *newest = entry,
            Some(newest) if newest.block.number >= block.number => {
                return Err(UndoError::OutOfOrder)
            }
            _ => self.entries.push_back(entry),
        }
        let cutoff = block.number.saturating_sub(self.depth);
        while self
            .entries
            .get(1)
            .is_some_and(|next| next.block.number < cutoff)
        {
            self.entries.pop_front();
        }
        Ok(())
    }

    /// Steps back past the block of a removed log.
    pub fn rollback(&mut self, removed: &BlockRef) -> Rollback<S> {
        let newest_below = |newest: &Entry<S>| newest.block.number < removed.number;
        if self.entries.back().is_none_or(newest_below) {
            return Rollback::AlreadyDone;
        }
        let at_removed = self
            .entries
            .iter()
            .find(|entry| entry.block.number == removed.number);
        if at_removed.is_some_and(|entry| entry.block.hash != removed.hash) {
            return Rollback::Mismatch;
        }
        let keep = self
            .entries
            .partition_point(|entry| entry.block.number < removed.number);
        if keep == 0 {
            return Rollback::TooDeep;
        }
        self.entries.truncate(keep);
        // `keep` is at least one, so the `None` arm is never reached; the
        // module's lints refuse the `expect` that would say so.
        match self.entries.back() {
            Some(entry) => Rollback::Restored {
                block: entry.block,
                log_index: entry.log_index,
                state: Arc::clone(&entry.state),
            },
            None => Rollback::TooDeep,
        }
    }

    /// The newest entry at or below block `number`.
    pub fn state_at(&self, number: u64) -> Option<&Entry<S>> {
        self.entries
            .iter()
            .rev()
            .find(|entry| entry.block.number <= number)
    }
}

#[cfg(test)]
#[allow(clippy::panic, clippy::unwrap_used, reason = "a test panics to fail")]
mod tests {
    use alloy_primitives::B256;

    use super::*;

    fn block(number: u64, hash: u8) -> BlockRef {
        BlockRef {
            number,
            hash: B256::repeat_byte(hash),
        }
    }

    fn numbers(buffer: &UndoBuffer<u32>) -> Vec<u64> {
        buffer
            .entries
            .iter()
            .map(|entry| entry.block.number)
            .collect()
    }

    fn restored(rollback: Rollback<u32>) -> (u64, u32, u32) {
        match rollback {
            Rollback::Restored {
                block,
                log_index,
                state,
            } => (block.number, log_index, *state),
            other => panic!("not restored: {other:?}"),
        }
    }

    #[test]
    fn new_holds_the_base_snapshot() {
        let buffer = UndoBuffer::new(4, block(100, 1), Arc::new(7));
        let base = buffer.state_at(100).unwrap();
        assert_eq!(
            (base.block(), base.log_index(), **base.state()),
            (&block(100, 1), u32::MAX, 7)
        );
    }

    #[test]
    fn record_replaces_the_same_block_and_pushes_a_higher_one() {
        let mut buffer = UndoBuffer::new(4, block(100, 1), Arc::new(0));
        buffer.record(&block(101, 2), 0, Arc::new(1)).unwrap();
        buffer.record(&block(101, 2), 3, Arc::new(2)).unwrap();
        buffer.record(&block(103, 3), 1, Arc::new(3)).unwrap();
        assert_eq!(numbers(&buffer), vec![100, 101, 103]);
        assert_eq!(buffer.state_at(101).unwrap().log_index(), 3);
        assert_eq!(**buffer.state_at(102).unwrap().state(), 2);
    }

    #[test]
    fn record_refuses_anything_else() {
        let mut buffer = UndoBuffer::new(4, block(100, 1), Arc::new(0));
        buffer.record(&block(101, 2), 0, Arc::new(1)).unwrap();
        assert_eq!(
            buffer.record(&block(101, 9), 1, Arc::new(2)),
            Err(UndoError::OutOfOrder)
        );
        assert_eq!(
            buffer.record(&block(100, 1), 1, Arc::new(2)),
            Err(UndoError::OutOfOrder)
        );
        assert_eq!(numbers(&buffer), vec![100, 101]);
    }

    #[test]
    fn record_drops_past_the_depth_but_keeps_a_floor() {
        let mut buffer = UndoBuffer::new(4, block(100, 1), Arc::new(0));
        for number in [101, 102, 103] {
            buffer.record(&block(number, 2), 0, Arc::new(0)).unwrap();
        }
        // 107 - 4 = 103: entries below 103 go, but 102 stays as the floor.
        buffer.record(&block(107, 2), 0, Arc::new(0)).unwrap();
        assert_eq!(numbers(&buffer), vec![102, 103, 107]);
        // Far ahead, only the floor and the newest are left.
        buffer.record(&block(200, 2), 0, Arc::new(0)).unwrap();
        assert_eq!(numbers(&buffer), vec![107, 200]);
    }

    #[test]
    fn rollback_case_1_already_done() {
        let mut buffer = UndoBuffer::new(4, block(100, 1), Arc::new(0));
        buffer.record(&block(101, 2), 0, Arc::new(1)).unwrap();
        assert_eq!(buffer.rollback(&block(102, 3)), Rollback::AlreadyDone);
        assert_eq!(numbers(&buffer), vec![100, 101]);
    }

    #[test]
    fn rollback_case_2_mismatch() {
        let mut buffer = UndoBuffer::new(4, block(100, 1), Arc::new(0));
        buffer.record(&block(101, 2), 0, Arc::new(1)).unwrap();
        assert_eq!(buffer.rollback(&block(101, 9)), Rollback::Mismatch);
        // Mismatch is tried before too-deep.
        assert_eq!(buffer.rollback(&block(100, 9)), Rollback::Mismatch);
        assert_eq!(numbers(&buffer), vec![100, 101]);
    }

    #[test]
    fn rollback_case_3_too_deep() {
        let mut buffer = UndoBuffer::new(4, block(100, 1), Arc::new(0));
        buffer.record(&block(101, 2), 0, Arc::new(1)).unwrap();
        assert_eq!(buffer.rollback(&block(100, 1)), Rollback::TooDeep);
        assert_eq!(buffer.rollback(&block(99, 1)), Rollback::TooDeep);
    }

    #[test]
    fn rollback_case_4_restores_the_newest_left() {
        let mut buffer = UndoBuffer::new(4, block(100, 1), Arc::new(0));
        buffer.record(&block(101, 2), 5, Arc::new(1)).unwrap();
        buffer.record(&block(103, 3), 0, Arc::new(2)).unwrap();
        buffer.record(&block(104, 4), 0, Arc::new(3)).unwrap();
        // 102 had no entry: everything from 102 up goes.
        assert_eq!(restored(buffer.rollback(&block(102, 8))), (101, 5, 1));
        assert_eq!(numbers(&buffer), vec![100, 101]);
        assert_eq!(
            restored(buffer.rollback(&block(101, 2))),
            (100, u32::MAX, 0)
        );
    }

    #[test]
    fn state_at_is_the_newest_at_or_below() {
        let mut buffer = UndoBuffer::new(4, block(100, 1), Arc::new(0));
        buffer.record(&block(103, 2), 0, Arc::new(1)).unwrap();
        assert!(buffer.state_at(99).is_none());
        assert_eq!(**buffer.state_at(102).unwrap().state(), 0);
        assert_eq!(**buffer.state_at(103).unwrap().state(), 1);
        assert_eq!(**buffer.state_at(u64::MAX).unwrap().state(), 1);
    }
}
