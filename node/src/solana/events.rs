//! What the Geyser stream hands a subscriber: the interest it names, and the
//! events that come back (writes, transactions, slot phases and losses).
//! Pure values with no network code (`docs/node/supervisor.md`, "The Solana
//! chain types").

use super::{Account, ChainTx, Signature};
use crate::evm::LostCause;
use crate::manifest::Address;
use crate::model::UnixMicros;

/// What one subscriber wants: the accounts whose writes it reads, and the
/// addresses whose transactions it reads. An address with no account yet
/// may be named; its first write arrives like any other. Only Solana
/// addresses name anything: another chain's address matches nothing.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Interest {
    pub accounts: Vec<Address>,
    pub mentions: Vec<Address>,
}

/// One event of a subscription.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ChainEvent {
    Write(AccountWrite),
    Tx(ChainTx),
    Slot(SlotEvent),
    /// The subscription has ended, and this is its last event: its user
    /// excludes whatever the subscription fed, then resyncs from a fresh
    /// account read.
    Lost(LostCause),
}

/// One write to an account: where and when in the chain, the transaction
/// that made it, and the account as it stands after it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AccountWrite {
    pub address: Address,
    pub slot: u64,
    pub write_version: u64,
    /// The transaction that wrote it; `None` for a write no transaction
    /// made.
    pub signature: Option<Signature>,
    pub account: Account,
    pub received: UnixMicros,
}

/// A slot's step on its way to final, or its end as a dropped block.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SlotEvent {
    pub slot: u64,
    /// The parent slot, when the provider names it.
    pub parent: Option<u64>,
    pub phase: SlotPhase,
    /// The block's time, carried by `Complete` only, and only when the
    /// provider knows it; one before 1970 or past the node's range reads as
    /// unknown.
    pub chain_time: Option<UnixMicros>,
    pub received: UnixMicros,
}

/// The phases a subscriber is told of. Confirmed is not carried: since
/// Alpenglow it is the same state as finalized.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SlotPhase {
    /// Every write and transaction of the slot's block has been delivered:
    /// sent when the block's meta arrives, which follows them all.
    Complete,
    Finalized,
    /// The block was dropped.
    Dead,
}

/// Where a write stands in its account's order: by slot, then by write
/// version. The client delivers in arrival order and never reorders; a user
/// holding a write asks whether a new one is newer.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct WriteOrder {
    // The field order is the comparison's: slot first.
    pub slot: u64,
    pub write_version: u64,
}

impl WriteOrder {
    /// The place `write` holds in its account's order.
    pub fn of(write: &AccountWrite) -> WriteOrder {
        WriteOrder {
            slot: write.slot,
            write_version: write.write_version,
        }
    }

    /// Whether a write at `self` is newer than the one `held`; the same
    /// place is not newer.
    pub fn is_newer_than(self, held: WriteOrder) -> bool {
        self > held
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn order(slot: u64, write_version: u64) -> WriteOrder {
        WriteOrder {
            slot,
            write_version,
        }
    }

    #[test]
    fn a_later_slot_is_newer_whatever_the_write_version() {
        assert!(order(11, 1).is_newer_than(order(10, 900)));
        assert!(!order(10, 900).is_newer_than(order(11, 1)));
    }

    #[test]
    fn within_a_slot_the_write_version_orders() {
        assert!(order(10, 6).is_newer_than(order(10, 5)));
        assert!(!order(10, 5).is_newer_than(order(10, 6)));
    }

    #[test]
    fn the_same_place_is_not_newer() {
        assert!(!order(10, 5).is_newer_than(order(10, 5)));
    }

    #[test]
    fn a_write_is_placed_by_its_slot_and_write_version() {
        let write = AccountWrite {
            address: Address::Solana([1; 32]),
            slot: 7,
            write_version: 3,
            signature: None,
            account: Account {
                owner: Address::Solana([2; 32]),
                lamports: 1,
                data: Vec::new(),
            },
            received: UnixMicros(0),
        };
        assert_eq!(WriteOrder::of(&write), order(7, 3));
    }
}
