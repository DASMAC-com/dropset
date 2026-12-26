//! The sampler: one task for every venue that, every sample interval,
//! sends a `Sample` record of each live book, so the recorded book has an
//! even grid. A live pool is skipped until a pool sample has an insert.
//! No adapter samples. See `docs/node/supervisor.md`, "The state store".

#[cfg(test)]
mod tests;

use std::sync::Arc;
use std::time::Duration;

use tokio::time::{interval_at, Instant, MissedTickBehavior};

use super::{Clock, StateStore};
use crate::model::{AdapterError, MarketId, MarketState, Quote, Snapshot, UnixMicros};
use crate::records::{Record, RecordSender, SampleBody};
use crate::settings::{Module, Modules};
use crate::supervisor::run_loop::{RegisterError, Supervisor};
use crate::supervisor::task::{Stop, TaskSpec};
use crate::supervisor::{Runs, TaskId, TaskKind};

/// What the sampler reads and sends through. Cheap to clone.
#[derive(Clone)]
pub struct SamplerParts {
    /// Its markets are listed afresh at each tick, so a reload's added and
    /// removed markets are sampled from the next tick.
    pub store: Arc<StateStore>,
    pub records: RecordSender,
    /// `DROPSET_NODE_SAMPLE_SECS`.
    pub every: Duration,
    /// Read once per tick.
    pub clock: Clock,
}

/// Registers the sampler when both the `ingest` and the `record` modules
/// are on; true if it did. The start calls it only with the Postgres sink,
/// whose sample table stores what it sends.
pub fn register(
    supervisor: &mut Supervisor,
    modules: &Modules,
    parts: SamplerParts,
) -> Result<bool, RegisterError> {
    if !(modules.has(Module::Ingest) && modules.has(Module::Record)) {
        return Ok(false);
    }
    supervisor.register(spec(parts))?;
    Ok(true)
}

/// The sampler's task. It owns no market, and it ends `Ok` on its stop.
pub fn spec(parts: SamplerParts) -> TaskSpec {
    let id = TaskId::new(TaskKind::Sampler, None).unwrap_or_else(|_| unreachable!("no name"));
    TaskSpec::new(
        id,
        TaskKind::Sampler,
        vec![],
        Runs::Forever,
        move |context| {
            let parts = parts.clone();
            async move {
                parts.run(&context.stop).await;
                Ok::<(), AdapterError>(())
            }
        },
    )
}

impl SamplerParts {
    /// One run: the first tick one interval after it starts, then one
    /// every interval. A late tick is followed by one full interval, with
    /// no catch-up. Ends at the stop, with no last sample.
    pub async fn run(&self, stop: &Stop) {
        let mut ticks = interval_at(Instant::now() + self.every, self.every);
        ticks.set_missed_tick_behavior(MissedTickBehavior::Delay);
        loop {
            tokio::select! {
                biased;
                () = stop.wait() => return,
                _ = ticks.tick() => self.tick(),
            }
        }
    }

    /// One tick: a sample of every live book, moved since the last tick or
    /// not, each with the tick's one clock reading. A market not live, or
    /// removed since the listing, sends nothing. A refused send is the
    /// queue's drop; the next tick sends a fresh sample.
    fn tick(&self) {
        let at = (self.clock)();
        for market in self.store.markets() {
            let Some(MarketState::Live { snapshot, .. }) = self.store.get(&market) else {
                continue;
            };
            // No record is sent before its insert exists, and a pool
            // sample has none yet: the task that adds it turns this on.
            // Every kind is named, so a new kind of copy must not compile
            // without a choice to send it here.
            match snapshot.as_ref() {
                Snapshot::Book(_) => {}
                Snapshot::Pool(_) => continue,
            }
            self.records.send(sample(market, &snapshot, at));
        }
    }
}

/// The sample of one live copy taken at `at`: its body is the copy's
/// levels or the pool itself, shared and not copied. Every kind is named,
/// so a new kind of copy must not compile without a body here.
fn sample(market: MarketId, snapshot: &Snapshot, at: UnixMicros) -> Record {
    match snapshot {
        Snapshot::Book(book) => {
            let (bids, asks) = book.levels();
            Record::Sample {
                market,
                version: book.version(),
                at,
                venue_time: book.venue_time(),
                received: book.received(),
                base_decimals: book.base_decimals(),
                quote_decimals: book.quote_decimals(),
                body: SampleBody::Book {
                    price_decimals: book.price_decimals(),
                    bids,
                    asks,
                },
            }
        }
        Snapshot::Pool(pool) => Record::Sample {
            market,
            version: *Quote::version(pool.as_ref()),
            at,
            venue_time: Quote::venue_time(pool.as_ref()),
            received: Quote::received(pool.as_ref()),
            base_decimals: pool.base_decimals(),
            quote_decimals: pool.quote_decimals(),
            body: SampleBody::Pool(Arc::clone(pool)),
        },
    }
}
