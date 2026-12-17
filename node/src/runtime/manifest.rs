//! The loaded manifest's way into the running node: where it is handed on,
//! what is printed of it, and the refusal that stops the start
//! (`docs/node.md`, "The manifest in memory"). The start runs each once;
//! the reload runs them again.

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

/// What a good load prints: the settings' line for each RPC variable that
/// names no chain in the manifest, then the manifest's own lines.
pub fn print_loaded(log: &Logger, settings: &Settings, manifest: &Manifest) {
    let chains: Vec<&str> = manifest.chains.keys().map(|name| name.as_str()).collect();
    // Plain text, as the settings' other lines.
    for line in settings.unmatched_rpc_lines(&chains) {
        println!("{line}");
    }
    for line in manifest.log_lines() {
        log.log(&line);
    }
}

/// The start's failed load: `manifest refused`, then `fatal`, exit 2.
pub fn refused(log: &Logger, error: &LoadError) -> ExitCode {
    log.log(&refused_line(error));
    fatal(log, FatalError::ManifestNotLoaded)
}

fn refused_line(error: &LoadError) -> Line {
    match error {
        LoadError::Database(text) => Line::ManifestRefused {
            rev: None,
            errors: vec![text.clone()],
        },
        LoadError::Refused { rev, errors } => Line::ManifestRefused {
            rev: Some(*rev),
            errors: errors.clone(),
        },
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
    use crate::manifest::VenueSpec;
    use crate::messaging::topic;
    use crate::model::{ChainName, Exchange, VenueId};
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
    fn a_hand_on_writes_the_board_and_publishes() {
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
}
