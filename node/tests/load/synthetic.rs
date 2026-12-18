//! The load test's synthetic adapter: the real `Adapter` trait, run by the
//! real supervisor, publishing made-up copies of its markets at a planned
//! rate. Test code only; the node's binary never holds it.

use std::sync::Arc;
use std::time::Duration;

use bytes::Bytes;
use tokio::sync::{mpsc, watch};
use tokio::time::{sleep_until, Instant};

use crate::model::{
    Adapter, AdapterError, Amount, BookParts, BookSnapshot, Level, Mark, MarketId, OrderRules,
    Publish, Snapshot, StateVersion, UnixMicros, VenueId,
};
use crate::records::queue::VenueKind;
use crate::records::{Record, RecordSender};
use crate::supervisor::task::TaskContext;

/// Microseconds in a second.
const MICROS_PER_SEC: u64 = 1_000_000;

/// One stretch of the load: `rate` updates a second across every venue,
/// for `secs` seconds.
#[derive(Clone, Copy, Debug)]
pub struct Phase {
    pub rate: u64,
    pub secs: u64,
}

impl Phase {
    /// The updates each of `venues` publishes over the phase.
    pub fn per_venue(self, venues: u64) -> u64 {
        self.rate * self.secs / venues
    }

    /// The time between two of one venue's updates.
    fn gap(self, venues: u64) -> Duration {
        Duration::from_micros(MICROS_PER_SEC * venues / self.rate)
    }
}

/// A venue's word that it has published the whole of one phase.
#[derive(Debug)]
pub struct PhaseDone {
    pub venue: VenueId,
    pub phase: usize,
    /// Every live copy it has published so far, the first ones included.
    pub published: u64,
}

/// What every venue's adapter shares.
pub struct Plan {
    pub venues: u64,
    pub phases: Vec<Phase>,
    /// The queue's sender, which each venue sends its raw messages on.
    pub records: RecordSender,
    /// Phase `i` starts once this reads at least `i`, so the test can read
    /// the lag between two phases with no venue publishing.
    pub go: watch::Receiver<usize>,
    pub done: mpsc::UnboundedSender<PhaseDone>,
}

/// One venue instance's adapter over its markets.
pub struct Synthetic {
    pub venue: VenueId,
    pub markets: Vec<MarketId>,
    pub plan: Arc<Plan>,
}

impl Adapter for Synthetic {
    async fn run(self, ctx: TaskContext) -> Result<(), AdapterError> {
        let records = self.plan.records.for_venue(Some(VenueKind::Exchange));
        let mut feed = Feed {
            venue: &self.venue,
            records: &records,
            ctx: &ctx,
            sequence: 0,
        };
        // Each market's first copy is a rebuild, taking it live.
        for market in &self.markets {
            feed.update(market, true);
        }
        let mut go = self.plan.go.clone();
        let venues = self.plan.venues;
        for (index, phase) in self.plan.phases.iter().enumerate() {
            tokio::select! {
                _ = ctx.stop.wait() => return Ok(()),
                started = go.wait_for(|go| *go >= index) => {
                    if started.is_err() {
                        return Err(AdapterError::Failed("the test went away".into()));
                    }
                }
            }
            let gap = phase.gap(venues);
            let mut due = Instant::now();
            for n in 0..phase.per_venue(venues) {
                due += gap;
                tokio::select! {
                    _ = ctx.stop.wait() => return Ok(()),
                    () = sleep_until(due) => {}
                }
                let market = &self.markets[usize::try_from(n).unwrap() % self.markets.len()];
                feed.update(market, false);
            }
            let done = PhaseDone {
                venue: self.venue.clone(),
                phase: index,
                published: feed.sequence,
            };
            if self.plan.done.send(done).is_err() {
                return Err(AdapterError::Failed("the test went away".into()));
            }
        }
        ctx.stop.wait().await;
        Ok(())
    }
}

/// One run's publishing side.
struct Feed<'a> {
    venue: &'a VenueId,
    records: &'a RecordSender,
    ctx: &'a TaskContext,
    /// The venue's message number, one per copy, which is also the count of
    /// copies published.
    sequence: u64,
}

impl Feed<'_> {
    /// Takes one made-up message for `market` as if it had just arrived:
    /// stamps it received, sends it raw, and publishes the copy built from
    /// it, a rebuild when `rebuild`.
    fn update(&mut self, market: &MarketId, rebuild: bool) {
        let received = UnixMicros::now();
        self.sequence += 1;
        let text = format!(
            r#"{{"type":"l2update","product_id":"{market}","sequence":{},"changes":[["buy","99","5"]]}}"#,
            self.sequence
        );
        self.records.send(Record::Raw {
            venue: self.venue.clone(),
            market: Some(market.clone()),
            received,
            bytes: Bytes::from(text),
        });
        let mark = Mark::Sequence(self.sequence);
        let state = &self.ctx.state;
        let version = if rebuild {
            state.new_generation(market, mark)
        } else {
            state.next_version(market, mark)
        };
        let snapshot = Snapshot::Book(book(market, version, received, self.sequence));
        state.publish(market, Publish::Live(Arc::new(snapshot)));
    }
}

/// A one-level book on each side, its sizes moving with `sequence`.
fn book(
    market: &MarketId,
    version: StateVersion,
    received: UnixMicros,
    sequence: u64,
) -> BookSnapshot {
    let level = |price, size| Level {
        price,
        size: Amount(size),
    };
    let size = 1 + u128::from(sequence % 100);
    let parts = BookParts {
        market: market.clone(),
        version,
        venue_time: None,
        received,
        price_decimals: 4,
        rules: OrderRules {
            size_step: Amount(1),
            min_size: Amount(0),
            min_value: None,
        },
        base_decimals: 6,
        quote_decimals: 6,
        bids: vec![level(99, size)],
        asks: vec![level(101, size)],
        depth_limit: None,
    };
    BookSnapshot::new(parts).unwrap()
}
