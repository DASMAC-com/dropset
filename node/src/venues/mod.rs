//! What every venue's adapter shares: the one value it is built from, the
//! map from an exchange to its adapter, the ingest task that runs one, and
//! the number parser. Each venue's own code goes in a module of its own
//! here. The start and every manifest reload build their ingest tasks
//! through `ingest::ingest_spec`, which builds them here. See
//! `docs/node/supervisor.md`, "The ingest tasks".

pub mod number;
#[cfg(test)]
mod tests;

use std::sync::Arc;

use crate::manifest::{ChainKind, IngestInput, VenueSpec};
use crate::model::{Exchange, MarketId};
use crate::records::queue::VenueKind;
use crate::records::RecordSender;
use crate::state::StateWriter;
use crate::supervisor::task::{TaskContext, TaskFuture, TaskSpec};
use crate::supervisor::{Runs, TaskId, TaskKind};

/// Everything one fresh adapter is built from, made anew at every start of
/// its task, so nothing is carried from one run to the next. It holds no
/// credentials.
pub struct AdapterParts {
    /// The venue's manifest entry, its markets among it.
    pub venue: VenueSpec,
    /// This run's handle on the venue's markets: the one the supervisor
    /// built for the run and ends with it.
    pub state: StateWriter,
    /// The exchange sender on an exchange venue, the chain sender on a
    /// chain venue.
    pub records: RecordSender,
    /// Whether the venue's raw messages are recorded
    /// (`Manifest::records_raw`), read from the running manifest at this
    /// start, so a reload's new retention rules reach the next run.
    pub raw: bool,
}

/// Builds one adapter from its parts and runs it with the run's context.
/// A plain function, so the map below holds no state.
pub type Factory = fn(AdapterParts, TaskContext) -> TaskFuture;

/// The factory of `exchange`'s adapter, or `None` while that adapter is
/// not built. Each venue's build replaces its own `None`.
pub fn factory(exchange: Exchange) -> Option<Factory> {
    match exchange {
        Exchange::Kraken
        | Exchange::Coinbase
        | Exchange::Orca
        | Exchange::UniswapV3
        | Exchange::UniswapV4
        | Exchange::Aerodrome => None,
    }
}

/// The ingest task `id` runs for `input`, through the factory `factory`
/// gives for its venue's exchange, or `None` when that exchange has no
/// adapter. A task on an EVM chain, which reads every venue on the chain,
/// is not one venue's adapter, so it is `None` too. The task runs for good
/// over its venue's markets, and each start builds a fresh adapter from
/// fresh parts.
pub fn spec(
    id: &TaskId,
    input: &IngestInput,
    records: &RecordSender,
    factory: impl Fn(Exchange) -> Option<Factory>,
) -> Option<TaskSpec> {
    let evm = input
        .chain
        .as_ref()
        .is_some_and(|chain| chain.kind == ChainKind::Evm);
    let [venue] = input.venues.as_slice() else {
        return None;
    };
    if evm {
        return None;
    }
    let build = factory(venue.exchange)?;
    let kind = match venue.chain {
        Some(_) => VenueKind::Chain,
        None => VenueKind::Exchange,
    };
    let records = records.for_venue(Some(kind));
    let markets: Vec<MarketId> = venue.markets.iter().map(|m| m.id.clone()).collect();
    let venue = Arc::new(venue.clone());
    Some(TaskSpec::new(
        id.clone(),
        TaskKind::Ingest,
        markets,
        Runs::Forever,
        move |context: TaskContext| {
            let raw = context.topics.manifest().latest().records_raw(&venue.id);
            let parts = AdapterParts {
                venue: VenueSpec::clone(&venue),
                state: context.state.clone(),
                records: records.clone(),
                raw,
            };
            build(parts, context)
        },
    ))
}
