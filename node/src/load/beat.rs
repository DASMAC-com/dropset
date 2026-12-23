//! What the heartbeat's loop prints from the load counters: one
//! `heartbeat venue` line per venue instance at each beat, and a
//! `falling behind` or `caught up` line where a venue or the queue starts
//! or stops running late. See `docs/node/running.md`, "The heartbeat".
//!
//! The counters keep totals that are never reset; this remembers what it
//! last printed and subtracts. It is the one taker of each venue's
//! histograms, and reads atomics only, but for the writer's per-venue byte
//! totals, copied out from behind the lock the writer takes once per
//! accepted batch.

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, PoisonError};

use super::venue::VenueLoadReader;
use crate::logger::{Behind, Line, VenueBeat};
use crate::model::VenueId;
use crate::writer::WriterFigures;

/// A venue is falling behind while its update lag at the 99th percentile
/// over the interval is above this many milliseconds. Fixed, not a setting.
pub const LAG_BEHIND_MS: u64 = 250;

/// One venue instance as the heartbeat watches it.
#[derive(Debug)]
struct Watched {
    venue: VenueId,
    reader: VenueLoadReader,
    updates_printed: u64,
    resyncs_printed: u64,
    bytes_printed: u64,
    behind: bool,
}

/// The venues a manifest hand-on gives the heartbeat, which takes them at its
/// next beat: the running manifest's venue ids in its order, and the reading
/// side of the counters of each venue new to the store. Shared by the hand-on
/// and the heartbeat; two hand-ons before a beat keep the later order and
/// both sets of readers.
#[derive(Clone, Debug, Default)]
pub struct VenueInbox(Arc<Mutex<Option<Handed>>>);

#[derive(Debug, Default)]
struct Handed {
    order: Vec<VenueId>,
    readers: Vec<(VenueId, VenueLoadReader)>,
}

impl VenueInbox {
    /// Hands on `order`, the running manifest's venues, and `readers`.
    pub fn hand(&self, order: Vec<VenueId>, readers: Vec<(VenueId, VenueLoadReader)>) {
        let mut slot = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        let handed = slot.get_or_insert_with(Handed::default);
        handed.order = order;
        handed.readers.extend(readers);
    }

    fn take(&self) -> Option<Handed> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner).take()
    }
}

/// What the heartbeat remembers of the load between beats.
#[derive(Debug, Default)]
pub struct Load {
    /// In the manifest's order.
    venues: Vec<Watched>,
    /// Each venue a reload removed, kept with what was last printed, so
    /// one added back carries on from its totals.
    parked: BTreeMap<VenueId, Watched>,
    /// What the hand-on gives, taken at each beat.
    inbox: VenueInbox,
    /// The record queue's bound in bytes; `None` judges no queue.
    queue_bound: Option<u64>,
    queue_behind: bool,
}

impl Load {
    /// Watches each venue instance of `venues`, in their order, and the
    /// queue bounded at `queue_bound` bytes.
    pub fn new(
        venues: impl IntoIterator<Item = (VenueId, VenueLoadReader)>,
        queue_bound: u64,
    ) -> Self {
        let venues = venues
            .into_iter()
            .map(|(venue, reader)| Watched::new(venue, reader))
            .collect();
        Self {
            venues,
            queue_bound: Some(queue_bound),
            ..Self::default()
        }
    }

    /// Follows the venues the hand-on gives through `inbox`.
    pub fn with_inbox(mut self, inbox: VenueInbox) -> Self {
        self.inbox = inbox;
        self
    }

    /// Takes what the hand-on gave since the last beat: the venues watched
    /// become the running manifest's, in its order, a new venue with its
    /// new reader and a removed one parked.
    fn follow(&mut self) {
        let Some(handed) = self.inbox.take() else {
            return;
        };
        let mut all = std::mem::take(&mut self.parked);
        for watched in self.venues.drain(..) {
            all.insert(watched.venue.clone(), watched);
        }
        for (venue, reader) in handed.readers {
            all.insert(venue.clone(), Watched::new(venue, reader));
        }
        self.venues = handed
            .order
            .iter()
            .filter_map(|venue| all.remove(venue))
            .collect();
        self.parked = all;
    }

    /// The lines of beat `n`, to follow its `heartbeat` line: every venue's
    /// line, then each start or end of falling behind, the venues' in
    /// their order and the queue's last. `queue_bytes` is the beat's own
    /// reading. Nothing is judged on beat 0.
    pub fn beat(&mut self, n: u64, queue_bytes: u64, writer: &WriterFigures) -> Vec<Line> {
        self.follow();
        let bytes = if self.venues.is_empty() {
            BTreeMap::new()
        } else {
            writer.venue_bytes()
        };
        let mut lines = Vec::with_capacity(self.venues.len());
        let mut changes = Vec::new();
        for watched in &mut self.venues {
            let total = bytes.get(&watched.venue).copied().unwrap_or(0);
            let line = watched.beat(n, total);
            if n > 0 {
                let lag = Behind::Lag {
                    venue: line.venue.clone(),
                    lag_ms_p99: line.lag_ms_p99,
                };
                let late = line.lag_ms_p99.is_some_and(|ms| ms > LAG_BEHIND_MS);
                changes.extend(judge(&mut watched.behind, late, lag));
            }
            lines.push(Line::HeartbeatVenue(line));
        }
        if let Some(bound) = self.queue_bound.filter(|_| n > 0) {
            // Over half of the bound: twice the bytes above it, exactly.
            let late = u128::from(queue_bytes) * 2 > u128::from(bound);
            let queue = Behind::Queue { queue_bytes };
            changes.extend(judge(&mut self.queue_behind, late, queue));
        }
        lines.extend(changes);
        lines
    }
}

impl Watched {
    fn new(venue: VenueId, reader: VenueLoadReader) -> Self {
        Self {
            venue,
            reader,
            updates_printed: 0,
            resyncs_printed: 0,
            bytes_printed: 0,
            behind: false,
        }
    }

    /// The venue's line, `bytes_total` its writer's total now. Beat 0
    /// prints zero counts and no percentile whatever came before it, but
    /// still takes the histograms and keeps the totals, so beat 1 covers
    /// only the time since beat 0; the status counts are now, as ever.
    fn beat(&mut self, n: u64, bytes_total: u64) -> VenueBeat {
        let statuses = self.reader.statuses();
        let updates = self.reader.updates().get();
        let resyncs = self.reader.resyncs().get();
        let lag = self.reader.take_update_lag().p99_millis();
        let venue_lag = self.reader.take_venue_lag().p99_millis();
        let first = n == 0;
        let since = |total: u64, printed: u64| {
            if first {
                0
            } else {
                total.saturating_sub(printed)
            }
        };
        let line = VenueBeat {
            n,
            venue: self.venue.as_str().to_owned(),
            live: statuses.live,
            syncing: statuses.syncing,
            excluded: statuses.excluded,
            updates: since(updates, self.updates_printed),
            lag_ms_p99: lag.filter(|_| !first),
            venue_lag_ms_p99: venue_lag.filter(|_| !first),
            resyncs: since(resyncs, self.resyncs_printed),
            bytes_recorded: since(bytes_total, self.bytes_printed),
        };
        self.updates_printed = updates;
        self.resyncs_printed = resyncs;
        self.bytes_printed = bytes_total;
        line
    }
}

/// The line for a condition that was `behind` and is `late` now: a start,
/// an end, or nothing while it continues.
fn judge(behind: &mut bool, late: bool, about: Behind) -> Option<Line> {
    if *behind == late {
        return None;
    }
    *behind = late;
    Some(if late {
        Line::FallingBehind(about)
    } else {
        Line::CaughtUp(about)
    })
}

#[cfg(test)]
mod tests;
