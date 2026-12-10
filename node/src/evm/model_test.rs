// cspell:word rngs

//! The model test: random chain histories, fed through `StreamOrder` and
//! an `UndoBuffer` the way a consumer applies them, must leave the toy
//! state equal to the reference chain's after every message, or signal a
//! resync. A silent difference fails. After a dropped message the values
//! cannot see a difference, so a history is checked only up to its first
//! drop.

#![allow(
    clippy::arithmetic_side_effects,
    clippy::as_conversions,
    clippy::indexing_slicing,
    clippy::panic,
    clippy::unwrap_used,
    reason = "a test's arithmetic is the reference, and a test panics to fail"
)]

use std::sync::Arc;

use alloy_primitives::{Address, Bytes, B256};
use rand::rngs::StdRng;
use rand::{Rng, SeedableRng};

use super::{BlockRef, ChainLog, LogFilter, Rollback, StreamOrder, UndoBuffer};
use crate::model::UnixMicros;

const POOL: Address = Address::repeat_byte(0xdd);
const DEPTH: u64 = 4;
const BASE: u64 = 100;
const STEPS: usize = 80;
const SEEDS: u64 = 400;

/// One block of the reference chain above the base: the pool's logs in
/// it, as (log index, value).
struct Block {
    block: BlockRef,
    logs: Vec<(u32, u64)>,
}

/// One message the provider sends, and the reference state once the
/// chain change it reports has happened.
struct Message {
    log: ChainLog,
    removed: bool,
    expected: u64,
}

struct History {
    messages: Vec<Message>,
    /// Where the first dropped message would have been: from there on a
    /// state may differ unseen, so only states before it are checked.
    blind_from: Option<usize>,
}

fn chain_log(block: BlockRef, log_index: u32, value: u64) -> ChainLog {
    ChainLog {
        block,
        log_index,
        tx_hash: B256::ZERO,
        address: POOL,
        topics: Vec::new(),
        data: Bytes::copy_from_slice(&value.to_be_bytes()),
        received: UnixMicros(0),
        raw: Arc::from(""),
    }
}

fn value_of(log: &ChainLog) -> u64 {
    u64::from_be_bytes(log.data.as_ref().try_into().unwrap())
}

/// The fault knobs of one history.
struct Faults {
    /// Reorgs may replace more blocks than the buffer's depth.
    deep: bool,
    duplicates: bool,
    drops: bool,
}

/// Sends `log`, tagged with the sum of `applied` as its reference state;
/// on a faulty seed, drops it or sends it twice.
fn send(
    rng: &mut StdRng,
    faults: &Faults,
    history: &mut History,
    applied: &[(u64, u64)],
    log: ChainLog,
    removed: bool,
) {
    let expected = applied.iter().map(|(_, value)| value).sum();
    if faults.drops && rng.gen_ratio(1, 40) {
        history.blind_from.get_or_insert(history.messages.len());
        return;
    }
    let copies = if faults.duplicates && rng.gen_ratio(1, 40) {
        2
    } else {
        1
    };
    for _ in 0..copies {
        history.messages.push(Message {
            log: log.clone(),
            removed,
            expected,
        });
    }
}

/// Sends a stale repeat of a removed log, not marked removed. It changes
/// nothing on the chain, so a consumer that accepts it differs from the
/// reference.
fn send_stale(history: &mut History, applied: &[(u64, u64)], log: ChainLog) {
    history.messages.push(Message {
        log,
        removed: false,
        expected: applied.iter().map(|(_, value)| value).sum(),
    });
}

/// Builds a history: blocks extend the chain, and reorgs replace from one
/// block to more than `DEPTH` blocks. On some seeds messages are repeated,
/// at once or as a stale log of a removed block after its removal, or
/// dropped.
fn generate(seed: u64) -> History {
    let mut rng = StdRng::seed_from_u64(seed);
    let faults = Faults {
        deep: seed.is_multiple_of(2),
        duplicates: seed % 3 == 1,
        drops: seed % 5 == 2,
    };
    let mut chain: Vec<Block> = Vec::new();
    // The highest block number the chain has reached: a shallow seed's
    // reorgs, back to back, never reach `DEPTH` blocks below it.
    let mut highest = BASE;
    // A removed log held back, to be repeated after the next replacing log.
    let mut held_stale: Option<ChainLog> = None;
    // The reference: the pool's (block number, value) logs on the chain,
    // as far as sent.
    let mut applied: Vec<(u64, u64)> = Vec::new();
    let mut history = History {
        messages: Vec::new(),
        blind_from: None,
    };

    for _ in 0..STEPS {
        let tip = chain.last().map_or(BASE, |block| block.block.number);
        let longest = if faults.deep {
            DEPTH + 2
        } else {
            DEPTH.saturating_sub(highest - tip)
        };
        let longest = (longest as usize).min(chain.len());
        if longest > 0 && rng.gen_ratio(1, 4) {
            let replaced = rng.gen_range(1..=longest);
            let gone = chain.split_off(chain.len() - replaced);
            let mut removed: Vec<ChainLog> = gone
                .iter()
                .flat_map(|block| {
                    block
                        .logs
                        .iter()
                        .map(|&(index, value)| chain_log(block.block, index, value))
                })
                .collect();
            if rng.gen_bool(0.5) {
                removed.reverse();
            }
            for log in &removed {
                applied.retain(|&(number, _)| number < log.block.number);
                send(&mut rng, &faults, &mut history, &applied, log.clone(), true);
            }
            // A stale repeat: a removed log sent again, not marked removed,
            // at once or after the next replacing log.
            if faults.duplicates && !removed.is_empty() && rng.gen_ratio(1, 3) {
                let stale = removed[rng.gen_range(0..removed.len())].clone();
                if rng.gen_bool(0.5) {
                    send_stale(&mut history, &applied, stale);
                } else {
                    held_stale = Some(stale);
                }
            }
        } else {
            let number = tip + 1;
            highest = highest.max(number);
            let block = BlockRef {
                number,
                hash: B256::from(rng.gen::<[u8; 32]>()),
            };
            let mut logs = Vec::new();
            let mut index = 0u32;
            for _ in 0..rng.gen_range(0..=3) {
                index += rng.gen_range(0..3);
                logs.push((index, rng.gen_range(0..1_000)));
                index += 1;
            }
            for &(index, value) in &logs {
                applied.push((number, value));
                send(
                    &mut rng,
                    &faults,
                    &mut history,
                    &applied,
                    chain_log(block, index, value),
                    false,
                );
            }
            if !logs.is_empty() {
                if let Some(stale) = held_stale.take() {
                    send_stale(&mut history, &applied, stale);
                }
            }
            chain.push(Block { block, logs });
        }
    }
    history
}

/// How a history ended for the consumer.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Outcome {
    Completed,
    /// Any `check` error, `Mismatch` or `UndoError`.
    Resync,
    TooDeep,
}

/// The consumer's part: on a log, check, apply, record; on a removed
/// log, check, roll back. Asserts the state after every message before
/// the first dropped one.
fn consume(seed: u64, history: &History) -> Outcome {
    let filter = LogFilter::new(vec![POOL], Default::default()).unwrap();
    let mut order = StreamOrder::new(&filter);
    let base = BlockRef {
        number: BASE,
        hash: B256::ZERO,
    };
    let mut undo = UndoBuffer::new(DEPTH, base, Arc::new(0u64));
    let mut state = 0u64;
    for (at, message) in history.messages.iter().enumerate() {
        let log = &message.log;
        if order.check(log, message.removed).is_err() {
            return Outcome::Resync;
        }
        if message.removed {
            match undo.rollback(&log.block) {
                Rollback::Restored {
                    state: restored, ..
                } => state = *restored,
                Rollback::AlreadyDone => {}
                Rollback::TooDeep => return Outcome::TooDeep,
                Rollback::Mismatch => return Outcome::Resync,
            }
        } else {
            state += value_of(log);
            if undo
                .record(&log.block, log.log_index, Arc::new(state))
                .is_err()
            {
                return Outcome::Resync;
            }
        }
        if history.blind_from.is_none_or(|from| at < from) {
            assert_eq!(
                state, message.expected,
                "seed {seed}, message {at}: a silent difference"
            );
        }
    }
    Outcome::Completed
}

#[test]
fn every_history_matches_the_reference_or_resyncs() {
    let (mut completed, mut resyncs, mut too_deep) = (0, 0, 0);
    for seed in 0..SEEDS {
        let history = generate(seed);
        let outcome = consume(seed, &history);
        if history.blind_from.is_some() {
            continue;
        }
        match outcome {
            Outcome::Completed => completed += 1,
            Outcome::Resync => resyncs += 1,
            Outcome::TooDeep => too_deep += 1,
        }
    }
    // The histories reach every path: clean runs, resyncs, and reorgs
    // past the buffer's depth.
    assert!(
        completed > 0,
        "no history completed ({resyncs} resyncs, {too_deep} too deep)"
    );
    assert!(resyncs > 0, "no history ended in a resync");
    assert!(too_deep > 0, "no reorg went too deep");
}
