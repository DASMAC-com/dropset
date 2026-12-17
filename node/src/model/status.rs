//! Whether a market can be quoted from, and why not when it cannot.

/// The state of one market the node keeps.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Status {
    /// The copy is being built and is not yet usable.
    Syncing,
    /// The copy is current and usable.
    Live,
    /// The copy is not usable, for the reason given.
    Excluded(Reason),
}

/// Why a market is excluded. All but the supervisor's `Disconnected` are
/// raised by the market's adapter.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Reason {
    /// The connection is down, or the adapter failed or is being started
    /// again. Raised by the adapter, and by the supervisor once the adapter
    /// has ended.
    Disconnected,
    /// A sequence number was skipped. Raised by the adapter.
    Gap,
    /// The node's book does not reproduce the venue's checksum. Raised by
    /// the adapter.
    ChecksumMismatch,
    /// The chain rolled back further than the node can undo, or the undo
    /// did not match. Raised by the adapter.
    Reorg,
    /// Nothing arrived for longer than the venue's limit on a connection
    /// that claims to be up. Raised by the adapter.
    Silent,
    /// The best bid is at or above the best ask. Raised by the adapter.
    Crossed,
    /// A message that cannot be read or breaks a rule. Raised by the
    /// adapter.
    InvalidMessage,
    /// A pool model returned an error. Raised by the adapter.
    ModelError,
    /// A full re-read differs from the node's copy. Raised by the adapter.
    ReconcileMismatch,
    /// A pool the node refuses. Raised by the adapter.
    Unsupported,
    /// The venue says the market is not trading. Raised by the adapter.
    Halted,
    /// A manifest reload took the market away. Raised only by the state
    /// store, as the market's last state before its entry goes.
    Removed,
}

impl Reason {
    /// The reason's fixed name, in snake case.
    pub fn as_str(&self) -> &'static str {
        match self {
            Reason::Disconnected => "disconnected",
            Reason::Gap => "gap",
            Reason::ChecksumMismatch => "checksum_mismatch",
            Reason::Reorg => "reorg",
            Reason::Silent => "silent",
            Reason::Crossed => "crossed",
            Reason::InvalidMessage => "invalid_message",
            Reason::ModelError => "model_error",
            Reason::ReconcileMismatch => "reconcile_mismatch",
            Reason::Unsupported => "unsupported",
            Reason::Halted => "halted",
            Reason::Removed => "removed",
        }
    }
}

#[cfg(test)]
mod tests {
    use std::collections::HashSet;

    use super::*;

    /// Every reason beside the name it must print. The match makes a new
    /// variant fail the build here until it is listed.
    fn expected(reason: Reason) -> &'static str {
        match reason {
            Reason::Disconnected => "disconnected",
            Reason::Gap => "gap",
            Reason::ChecksumMismatch => "checksum_mismatch",
            Reason::Reorg => "reorg",
            Reason::Silent => "silent",
            Reason::Crossed => "crossed",
            Reason::InvalidMessage => "invalid_message",
            Reason::ModelError => "model_error",
            Reason::ReconcileMismatch => "reconcile_mismatch",
            Reason::Unsupported => "unsupported",
            Reason::Halted => "halted",
            Reason::Removed => "removed",
        }
    }

    const ALL: [Reason; 12] = [
        Reason::Disconnected,
        Reason::Gap,
        Reason::ChecksumMismatch,
        Reason::Reorg,
        Reason::Silent,
        Reason::Crossed,
        Reason::InvalidMessage,
        Reason::ModelError,
        Reason::ReconcileMismatch,
        Reason::Unsupported,
        Reason::Halted,
        Reason::Removed,
    ];

    #[test]
    fn every_reason_has_its_listed_name() {
        for reason in ALL {
            assert_eq!(reason.as_str(), expected(reason), "{reason:?}");
        }
    }

    #[test]
    fn every_name_is_distinct() {
        let names: HashSet<_> = ALL.iter().map(Reason::as_str).collect();
        assert_eq!(names.len(), ALL.len());
        let reasons: HashSet<_> = ALL.into_iter().collect();
        assert_eq!(reasons.len(), ALL.len());
    }

    #[test]
    fn an_exclusion_keeps_its_reason() {
        let statuses = [
            Status::Syncing,
            Status::Live,
            Status::Excluded(Reason::Gap),
            Status::Excluded(Reason::Halted),
        ];
        let distinct: HashSet<_> = statuses.into_iter().collect();
        assert_eq!(distinct.len(), statuses.len());
    }
}
