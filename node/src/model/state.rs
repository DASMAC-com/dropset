//! What the node holds for one market — loading, live with its copy, or
//! set aside for a reason — and the update an adapter publishes to change
//! it.

use std::sync::Arc;

use super::{Reason, Snapshot, Status, UnixMicros};

/// The state of one market the node keeps. Only a live market has a copy
/// to read, so a live market with no copy, or a set-aside market holding
/// an old one, cannot be written.
///
/// Every variant's `since` is when the market entered this status, not
/// when it last changed: a live market on its thousandth copy keeps the
/// `since` of its first. A change of reason is a change of status and gets
/// a new `since`. The state store stamps it; nothing else does.
#[derive(Clone, Debug)]
pub enum MarketState {
    /// The copy is being built and there is none to read yet.
    Syncing {
        /// When the market started syncing.
        since: UnixMicros,
    },
    /// The copy is current and can be read. A copy is never changed after
    /// it is built: a newer one replaces it whole.
    Live {
        /// The market's current copy.
        snapshot: Arc<Snapshot>,
        /// When the market went live.
        since: UnixMicros,
    },
    /// The market is set aside for `reason`, and its copy is dropped.
    Excluded {
        /// Why the market is set aside.
        reason: Reason,
        /// When the market was set aside for this reason.
        since: UnixMicros,
    },
}

impl MarketState {
    /// The market's status, without its copy or its time.
    pub fn status(&self) -> Status {
        match self {
            MarketState::Syncing { .. } => Status::Syncing,
            MarketState::Live { .. } => Status::Live,
            MarketState::Excluded { reason, .. } => Status::Excluded(*reason),
        }
    }

    /// When the market entered its status.
    pub fn since(&self) -> UnixMicros {
        match self {
            MarketState::Syncing { since }
            | MarketState::Live { since, .. }
            | MarketState::Excluded { since, .. } => *since,
        }
    }

    /// The market's copy: `Some` only when it is live.
    pub fn snapshot(&self) -> Option<&Arc<Snapshot>> {
        match self {
            MarketState::Live { snapshot, .. } => Some(snapshot),
            MarketState::Syncing { .. } | MarketState::Excluded { .. } => None,
        }
    }
}

/// The update an adapter publishes for one of its markets. It carries no
/// `since`: the state store stamps that when the status changes.
#[derive(Clone, Debug)]
#[cfg_attr(
    test,
    expect(dead_code, reason = "only the adapters build it, for the state store")
)]
pub enum Publish {
    /// The market's copy is being built, at first or after it was lost.
    Syncing,
    /// A new copy, ready to read.
    Live(Arc<Snapshot>),
    /// The market is set aside, for the reason given.
    Excluded(Reason),
}

#[cfg(test)]
#[expect(clippy::unwrap_used, reason = "a test panics to fail")]
mod tests {
    use super::*;
    use crate::model::{Amount, BookParts, BookSnapshot, Mark, MarketId, OrderRules, StateVersion};

    const AT: UnixMicros = UnixMicros(1_700_000_000_000_000);

    /// An empty book, which the book's checks accept.
    fn sample_snapshot() -> Snapshot {
        let parts = BookParts {
            market: MarketId::parse("coinbase:EURC-USDC").unwrap(),
            version: StateVersion {
                generation: 0,
                count: 0,
                mark: Mark::Sequence(1),
            },
            venue_time: None,
            received: AT,
            price_decimals: 2,
            rules: OrderRules {
                size_step: Amount(1),
                min_size: Amount(0),
                min_value: None,
            },
            base_decimals: 8,
            quote_decimals: 6,
            bids: vec![],
            asks: vec![],
            depth_limit: None,
        };
        Snapshot::Book(BookSnapshot::new(parts).unwrap())
    }

    #[test]
    fn a_syncing_market_has_its_status_and_time_and_no_copy() {
        let state = MarketState::Syncing { since: AT };
        assert_eq!(state.status(), Status::Syncing);
        assert_eq!(state.since(), AT);
        assert!(state.snapshot().is_none());
    }

    #[test]
    fn a_live_market_lends_its_copy() {
        let snapshot = Arc::new(sample_snapshot());
        let state = MarketState::Live {
            snapshot: Arc::clone(&snapshot),
            since: AT,
        };
        assert_eq!(state.status(), Status::Live);
        assert_eq!(state.since(), AT);
        let lent = state.snapshot().map(Arc::as_ptr);
        assert_eq!(lent, Some(Arc::as_ptr(&snapshot)));
    }

    #[test]
    fn an_excluded_market_keeps_its_reason_and_has_no_copy() {
        let state = MarketState::Excluded {
            reason: Reason::Gap,
            since: AT,
        };
        assert_eq!(state.status(), Status::Excluded(Reason::Gap));
        assert_eq!(state.since(), AT);
        assert!(state.snapshot().is_none());
    }
}
