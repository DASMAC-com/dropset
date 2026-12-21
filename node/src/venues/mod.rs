//! What every venue's adapter shares: the one value it is built from, the
//! map from an exchange to its adapter, the registration of one ingest
//! task per venue, and the number parser. Each venue's own code goes in a
//! module of its own here (`venues/kraken/`, `venues/coinbase/`). See
//! `docs/node/supervisor.md`, "The ingest tasks".

pub mod number;
#[cfg(test)]
mod tests;

use std::sync::Arc;

use crate::logger::{Line, Logger};
use crate::manifest::{Manifest, VenueSpec};
use crate::model::{Exchange, MarketId};
use crate::records::RecordSender;
use crate::settings::{Module, Modules};
use crate::state::StateWriter;
use crate::supervisor::run_loop::{RegisterError, Supervisor};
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
    /// (`Manifest::records_raw`).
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

/// Registers one ingest task per venue in `manifest`, when the `ingest`
/// module is on, each built through [`factory`]. A venue whose exchange has
/// no adapter yet gets no task and one `venue not built` line. Returns the
/// count registered.
pub fn register(
    supervisor: &mut Supervisor,
    modules: &Modules,
    manifest: &Manifest,
    records: &RecordSender,
    log: &Logger,
) -> Result<usize, RegisterError> {
    if !modules.has(Module::Ingest) {
        return Ok(0);
    }
    register_with(supervisor, manifest, records, log, factory)
}

/// [`register`] with the map from an exchange to its factory given, which
/// a test fills with a scripted adapter.
pub fn register_with(
    supervisor: &mut Supervisor,
    manifest: &Manifest,
    records: &RecordSender,
    log: &Logger,
    factory: impl Fn(Exchange) -> Option<Factory>,
) -> Result<usize, RegisterError> {
    let mut registered = 0;
    for venue in manifest.venues.values() {
        let Some(build) = factory(venue.exchange) else {
            log.log(&Line::VenueNotBuilt {
                venue: venue.id.to_string(),
                exchange: venue.exchange.as_str(),
            });
            continue;
        };
        let records = records.for_venue(manifest.venue_kind(&venue.id));
        let raw = manifest.records_raw(&venue.id);
        supervisor.register(spec(venue.clone(), records, raw, build))?;
        registered += 1;
    }
    Ok(registered)
}

/// The venue's task, `ingest:<venue>`, running forever over its markets.
/// Each start builds a fresh adapter from fresh parts.
fn spec(venue: VenueSpec, records: RecordSender, raw: bool, build: Factory) -> TaskSpec {
    let id = TaskId::ingest_venue(&venue.id);
    let markets: Vec<MarketId> = venue.markets.iter().map(|m| m.id.clone()).collect();
    let venue = Arc::new(venue);
    TaskSpec::new(
        id,
        TaskKind::Ingest,
        markets,
        Runs::Forever,
        move |context: TaskContext| {
            let parts = AdapterParts {
                venue: VenueSpec::clone(&venue),
                state: context.state.clone(),
                records: records.clone(),
                raw,
            };
            build(parts, context)
        },
    )
}
