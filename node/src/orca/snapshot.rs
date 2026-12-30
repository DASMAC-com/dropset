//! The copy of one Whirlpool pool a reader quotes from: the decoded pool
//! account whole, its held tick arrays, its oracle, the two mints' transfer
//! fees chosen for the clock's epoch, and the chain's time. Built once by a
//! checked constructor and never changed; an update builds a new one, and
//! each present array sits behind its own shared pointer, so a new copy
//! that changes only the pool account copies no array.

use std::fmt;
use std::mem::size_of;
use std::sync::Arc;

use orca_whirlpools_client::Whirlpool;
use orca_whirlpools_core::{OracleFacade, TickArrayFacade, TransferFee};
use solana_pubkey::Pubkey;

use super::accounts::{base_is_a, has_adaptive_fee};
use super::arrays::{ArrayState, HeldArray};
use super::chain::{ChainClock, MintAccount, MintFees};
use crate::model::{
    CostState, MarketId, Quote, QuoteAnswer, QuoteError, QuoteRequest, StateVersion, UnixMicros,
};

/// The most arrays a copy holds: the current one, two below, three above.
const MAX_ARRAYS: usize = 6;

/// The ticks in one array, as a tick-index factor.
const TICKS_PER_ARRAY: i32 = 88;

/// One held array as a copy is built from it: the array, and the pool its
/// account names, read only when the array is present.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ArrayPart {
    /// The array's start and what the copy knows of it.
    pub held: HeldArray,
    /// The pool the decoded account names; `None` when it is not present.
    pub pool: Option<Pubkey>,
}

/// One of the pair's mints as a copy is built from it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MintPart {
    /// The mint's address, the manifest's.
    pub address: Pubkey,
    /// What was read from it.
    pub account: MintAccount,
}

/// Everything a [`WhirlpoolSnapshot`] is built from, as plain fields.
#[derive(Clone, Debug)]
pub struct WhirlpoolParts {
    /// The market the pool is.
    pub market: MarketId,
    /// The label on this copy; its mark is the highest slot of any account
    /// in it.
    pub version: StateVersion,
    /// When the node received the last account applied.
    pub received: UnixMicros,
    /// The pool's address, the manifest's.
    pub address: Pubkey,
    /// The decoded pool account.
    pub pool: Whirlpool,
    /// The held arrays, ascending by start.
    pub arrays: Vec<ArrayPart>,
    /// The adaptive-fee oracle, present exactly when the pool has an
    /// adaptive fee.
    pub oracle: Option<OracleFacade>,
    /// The manifest's base token.
    pub base: MintPart,
    /// The manifest's quote token.
    pub quote: MintPart,
    /// The chain's clock, the last read.
    pub clock: ChainClock,
    /// When the node received that clock value.
    pub clock_read: UnixMicros,
}

/// Why a pool's copy cannot be built. When more than one applies, the one
/// given is the first in the order declared here. The adapter turns any of
/// them into `InvalidMessage`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SnapshotError {
    /// A present array's account names another pool; its start.
    ForeignArray(i32),
    /// More than six arrays, or two neighbors not one array's width apart
    /// in ascending order.
    Uneven,
    /// An oracle on a pool with no adaptive fee.
    UnexpectedOracle,
    /// No oracle on a pool with an adaptive fee.
    MissingOracle,
    /// The manifest's base and quote are not the pool's two mints.
    ForeignMints,
}

impl fmt::Display for SnapshotError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SnapshotError::ForeignArray(start) => {
                write!(f, "the tick array at {start} names another pool")
            }
            SnapshotError::Uneven => {
                f.write_str("the tick arrays are not evenly spaced by the pool's width")
            }
            SnapshotError::UnexpectedOracle => {
                f.write_str("an oracle on a pool with no adaptive fee")
            }
            SnapshotError::MissingOracle => f.write_str("no oracle on a pool with an adaptive fee"),
            SnapshotError::ForeignMints => f.write_str("the mint pair is not the pool's"),
        }
    }
}

impl std::error::Error for SnapshotError {}

/// One copy of a Whirlpool pool, checked when built.
///
/// Its fields are private, so a live one can be made only by
/// [`WhirlpoolSnapshot::new`], and a stored one only by [`body::decode`],
/// which holds the arrays' spacing and the oracle's presence to the same
/// rules. The pool account is boxed: at about 650 bytes it would otherwise
/// make every `Snapshot` that large.
#[derive(Clone, Debug)]
pub struct WhirlpoolSnapshot {
    market: MarketId,
    version: StateVersion,
    received: UnixMicros,
    pool: Box<Whirlpool>,
    arrays: Arc<[HeldArray]>,
    oracle: Option<OracleFacade>,
    transfer_fee_a: Option<TransferFee>,
    transfer_fee_b: Option<TransferFee>,
    epoch: u64,
    base_is_a: bool,
    base_decimals: u8,
    quote_decimals: u8,
    chain_time: i64,
    chain_time_read: UnixMicros,
}

/// The mint's transfer fee in force in `epoch`: the newer once the epoch
/// has reached its start, else the older; none without a setting. The
/// constructor calls it for each mint, with the clock's epoch.
pub fn fee_in(fees: Option<MintFees>, epoch: u64) -> Option<TransferFee> {
    let fees = fees?;
    let step = if epoch >= fees.newer.epoch {
        fees.newer
    } else {
        fees.older
    };
    Some(TransferFee {
        fee_bps: step.rate_bps,
        max_fee: step.cap,
    })
}

/// Whether `arrays` are at most six, each one array's width above the one
/// before. A tick spacing of zero has no width, so nothing is evenly
/// spaced by it.
fn evenly_spaced<'a>(arrays: impl Iterator<Item = &'a HeldArray>, tick_spacing: u16) -> bool {
    let Some(width) = i32::from(tick_spacing)
        .checked_mul(TICKS_PER_ARRAY)
        .filter(|width| *width > 0)
    else {
        return false;
    };
    let starts: Vec<i32> = arrays.map(|held| held.start).collect();
    starts.len() <= MAX_ARRAYS
        && starts.windows(2).all(|pair| match pair {
            [low, high] => low.checked_add(width) == Some(*high),
            _ => false,
        })
}

impl WhirlpoolSnapshot {
    /// Builds a copy, or says why the parts are refused, checked in the
    /// order `SnapshotError` declares. Each mint's transfer fee is chosen
    /// for the clock's epoch here.
    pub fn new(parts: WhirlpoolParts) -> Result<WhirlpoolSnapshot, SnapshotError> {
        let foreign = parts.arrays.iter().find(|part| {
            matches!(part.held.state, ArrayState::Present(_)) && part.pool != Some(parts.address)
        });
        if let Some(part) = foreign {
            return Err(SnapshotError::ForeignArray(part.held.start));
        }
        let held = parts.arrays.iter().map(|part| &part.held);
        if !evenly_spaced(held, parts.pool.tick_spacing) {
            return Err(SnapshotError::Uneven);
        }
        match (has_adaptive_fee(&parts.pool), parts.oracle.is_some()) {
            (false, true) => return Err(SnapshotError::UnexpectedOracle),
            (true, false) => return Err(SnapshotError::MissingOracle),
            _ => {}
        }
        let base_is_a = base_is_a(&parts.pool, &parts.base.address, &parts.quote.address)
            .ok_or(SnapshotError::ForeignMints)?;
        let (mint_a, mint_b) = if base_is_a {
            (parts.base, parts.quote)
        } else {
            (parts.quote, parts.base)
        };
        let epoch = parts.clock.epoch;
        Ok(WhirlpoolSnapshot {
            market: parts.market,
            version: parts.version,
            received: parts.received,
            pool: Box::new(parts.pool),
            arrays: parts.arrays.into_iter().map(|part| part.held).collect(),
            oracle: parts.oracle,
            transfer_fee_a: fee_in(mint_a.account.transfer_fee, epoch),
            transfer_fee_b: fee_in(mint_b.account.transfer_fee, epoch),
            epoch,
            base_is_a,
            base_decimals: parts.base.account.decimals,
            quote_decimals: parts.quote.account.decimals,
            chain_time: parts.clock.unix_timestamp,
            chain_time_read: parts.clock_read,
        })
    }

    /// The market the pool is.
    pub fn market(&self) -> &MarketId {
        &self.market
    }

    /// The label on this copy.
    pub fn version(&self) -> StateVersion {
        self.version
    }

    /// When the node received the last account applied.
    pub fn received(&self) -> UnixMicros {
        self.received
    }

    /// The decoded pool account.
    pub fn pool(&self) -> &Whirlpool {
        &self.pool
    }

    /// The held arrays, ascending by start.
    pub fn arrays(&self) -> &[HeldArray] {
        &self.arrays
    }

    /// The adaptive-fee oracle, when the pool has an adaptive fee.
    pub fn oracle(&self) -> Option<&OracleFacade> {
        self.oracle.as_ref()
    }

    /// Token A's transfer fee in force in the copy's `epoch()`, when its
    /// mint has one.
    pub fn transfer_fee_a(&self) -> Option<TransferFee> {
        self.transfer_fee_a
    }

    /// Token B's transfer fee in force in the copy's `epoch()`, when its
    /// mint has one.
    pub fn transfer_fee_b(&self) -> Option<TransferFee> {
        self.transfer_fee_b
    }

    /// The clock's epoch the transfer fees were chosen for.
    pub fn epoch(&self) -> u64 {
        self.epoch
    }

    /// Whether the manifest's base token is the pool's token A.
    pub fn base_is_a(&self) -> bool {
        self.base_is_a
    }

    /// The base token's decimals.
    pub fn base_decimals(&self) -> u8 {
        self.base_decimals
    }

    /// The quote token's decimals.
    pub fn quote_decimals(&self) -> u8 {
        self.quote_decimals
    }

    /// The chain's time at the last clock reading, in seconds since the
    /// Unix epoch.
    pub fn chain_time(&self) -> i64 {
        self.chain_time
    }

    /// When the node received that clock reading.
    pub fn chain_time_read(&self) -> UnixMicros {
        self.chain_time_read
    }

    /// The chain's time, in microseconds; `None` for a time before the
    /// Unix epoch or one past what `UnixMicros` holds.
    pub fn venue_time(&self) -> Option<UnixMicros> {
        u64::try_from(self.chain_time)
            .ok()?
            .checked_mul(1_000_000)
            .map(UnixMicros)
    }

    /// The bytes this copy holds on the heap: the market's text, the boxed
    /// pool account, the held-array list and each present array. Lengths,
    /// not what the allocator set aside; an array shared with an earlier
    /// copy is counted in full.
    pub fn heap_len(&self) -> usize {
        let present = self
            .arrays
            .iter()
            .filter(|held| matches!(held.state, ArrayState::Present(_)))
            .count();
        self.market
            .as_str()
            .len()
            .saturating_add(size_of::<Whirlpool>())
            .saturating_add(self.arrays.len().saturating_mul(size_of::<HeldArray>()))
            .saturating_add(present.saturating_mul(size_of::<TickArrayFacade>()))
    }
}

/// A pool answers the copy's own market, version, received time and
/// chain time, and quotes through Orca's core crate (`quote.rs`) at the
/// time `quote_time` gives for the request's `now`.
impl Quote for WhirlpoolSnapshot {
    fn market(&self) -> &MarketId {
        &self.market
    }

    fn version(&self) -> &StateVersion {
        &self.version
    }

    fn received(&self) -> UnixMicros {
        self.received
    }

    fn venue_time(&self) -> Option<UnixMicros> {
        WhirlpoolSnapshot::venue_time(self)
    }

    fn quote(&self, req: &QuoteRequest, costs: &CostState) -> Result<QuoteAnswer, QuoteError> {
        self.quote_now(req, costs)
    }
}

pub mod body;
pub(super) mod quote;

#[cfg(test)]
pub(crate) mod tests;
