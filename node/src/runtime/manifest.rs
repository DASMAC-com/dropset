//! The loaded manifest's way into the running node: where it is handed on,
//! what is printed of it, and the refusal that stops the start
//! (`docs/node/manifest.md`, "The manifest in memory"). The start runs each once;
//! the reload runs the hand-on and the printing again, and writes its own
//! refusal.

use std::process::ExitCode;
use std::sync::Arc;

use super::fatal;
use crate::cost::CostBoard;
use crate::logger::{FatalError, Line, Logger};
use crate::manifest::{LoadError, Manifest};
use crate::messaging::{Publisher, Reader};
use crate::settings::Settings;
use crate::writer::run::KindOf;

/// Where a loaded manifest goes: the cost board, and the manifest topic,
/// whose one owner is the loader holding this.
pub struct Handoff {
    pub cost: Arc<CostBoard>,
    pub topic: Publisher<Arc<Manifest>>,
}

impl Handoff {
    /// Hands `manifest` on: the cost board's write, then the publish.
    pub fn hand_on(&self, manifest: &Arc<Manifest>) {
        self.cost.set_manifest(Arc::clone(manifest));
        self.topic.publish(Arc::clone(manifest));
    }
}

/// What a good load prints: a `setting unused` line for each RPC variable
/// that names no chain in the manifest, then the manifest's own lines.
pub fn print_loaded(log: &Logger, settings: &Settings, manifest: &Manifest) {
    for line in unmatched_rpc(settings, manifest) {
        log.log(&line);
    }
    for line in manifest.log_lines() {
        log.log(&line);
    }
}

/// A `setting unused` line for each RPC variable naming no chain the
/// manifest holds.
fn unmatched_rpc(settings: &Settings, manifest: &Manifest) -> Vec<Line> {
    let chains: Vec<&str> = manifest.chains.keys().map(|name| name.as_str()).collect();
    settings.unmatched_rpc_lines(&chains)
}

/// The start's failed load: `manifest refused`, then `fatal`, exit 2.
pub fn refused(log: &Logger, error: &LoadError) -> ExitCode {
    log.log(&refused_line(error));
    fatal(log, FatalError::ManifestNotLoaded)
}

fn refused_line(error: &LoadError) -> Line {
    let (rev, errors) = refusal_parts(error.clone());
    Line::ManifestRefused { rev, errors }
}

/// A failed load's revision, `None` when the database was not read, and
/// its error lines, as the start's and the reload's refusals carry them.
pub(super) fn refusal_parts(error: LoadError) -> (Option<u64>, Vec<String>) {
    match error {
        LoadError::Database(text) => (None, vec![text]),
        LoadError::Refused { rev, errors } => (Some(rev), errors),
    }
}

/// The writer's lookup of a venue's kind, read from the manifest topic.
pub fn kind_of(manifest: Reader<Arc<Manifest>>) -> KindOf {
    Arc::new(move |venue| manifest.value().venue_kind(venue))
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use super::*;
    use crate::manifest::{ChainKind, ChainSpec, DataFee, VenueSpec};
    use crate::messaging::topic;
    use crate::model::{AssetId, ChainName, Exchange, VenueId};
    use crate::records::queue::VenueKind;

    fn venue(id: &str, exchange: Exchange, chain: Option<&str>) -> VenueSpec {
        VenueSpec {
            id: VenueId::parse(id).unwrap(),
            exchange,
            chain: chain.map(|name| ChainName::parse(name).unwrap()),
            contracts: BTreeMap::new(),
            depth: None,
            reconcile_secs: None,
            markets: Vec::new(),
        }
    }

    #[test]
    fn the_kind_of_a_venue_follows_the_last_published_manifest() {
        let published = topic(Arc::new(Manifest::for_test()));
        let lookup = kind_of(published.reader());
        let kraken = VenueId::parse("kraken").unwrap();
        let aerodrome = VenueId::parse("aerodrome-base").unwrap();
        assert_eq!(lookup(&kraken), None);
        let mut manifest = Manifest::for_test();
        for spec in [
            venue("kraken", Exchange::Kraken, None),
            venue("aerodrome-base", Exchange::Aerodrome, Some("base")),
        ] {
            manifest.venues.insert(spec.id.clone(), spec);
        }
        published.publish(Arc::new(manifest));
        assert_eq!(lookup(&kraken), Some(VenueKind::Exchange));
        assert_eq!(lookup(&aerodrome), Some(VenueKind::Chain));
    }

    #[test]
    fn a_refusal_names_the_revision_only_when_the_rows_were_read() {
        let down = refused_line(&LoadError::Database("timed out after 10 seconds".into()));
        assert_eq!(
            down,
            Line::ManifestRefused {
                rev: None,
                errors: vec!["timed out after 10 seconds".into()],
            }
        );
        let read = refused_line(&LoadError::Refused {
            rev: 4,
            errors: vec!["error: V16: chain base: no RPC list".into()],
        });
        assert!(matches!(read, Line::ManifestRefused { rev: Some(4), .. }));
    }

    #[test]
    fn a_hand_on_publishes_the_manifest_it_was_handed() {
        let handoff = Handoff {
            cost: Arc::new(CostBoard::new()),
            topic: topic(Arc::new(Manifest::for_test())),
        };
        let mut manifest = Manifest::for_test();
        manifest.revision = 9;
        let manifest = Arc::new(manifest);
        handoff.hand_on(&manifest);
        assert!(Arc::ptr_eq(&handoff.topic.value(), &manifest));
    }

    #[test]
    fn an_rpc_variable_naming_no_chain_of_the_manifest_gets_its_line() {
        let vars = [
            ("DROPSET_NODE_DB_HOST", "localhost"),
            ("DROPSET_NODE_DB_NAME", "dropset"),
            ("DROPSET_NODE_DB_PASSWORD", "local-only"),
            ("DROPSET_NODE_RPC_BASE", "https://a.example|wss://a.example"),
        ];
        let settings =
            Settings::from_env(vars.map(|(name, value)| (name.into(), value.into()))).unwrap();
        // The empty manifest names no chain, so `base`'s list is unused.
        assert_eq!(
            unmatched_rpc(&settings, &Manifest::for_test()),
            [Line::SettingUnused {
                name: "DROPSET_NODE_RPC_BASE".to_owned(),
            }]
        );
        let base = ChainName::parse("base").unwrap();
        let mut manifest = Manifest::for_test();
        manifest.chains.insert(
            base.clone(),
            ChainSpec {
                name: base,
                kind: ChainKind::Evm,
                chain_id: Some(8453),
                confirmations: 0,
                undo_depth: 0,
                poll_secs: None,
                data_fee: DataFee::None,
                gas_asset: AssetId::parse("ETH").unwrap(),
            },
        );
        assert!(unmatched_rpc(&settings, &manifest).is_empty());
    }
}
