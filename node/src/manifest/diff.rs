//! Two manifests compared task by task, so a reload restarts only the
//! ingest tasks whose input changed (`docs/node/manifest.md`, "The manifest in
//! memory"). Pure code: it reads two manifests and builds nothing.

use std::collections::btree_map::Entry;
use std::collections::BTreeMap;

use super::{ChainKind, ChainSpec, Manifest, VenueSpec};
use crate::model::ChainName;
use crate::supervisor::TaskId;

/// Everything one ingest task is built from: its chain's specification,
/// if it has a chain, and its venues in id order. A Solana chain's own
/// task has the chain and no venue.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct IngestInput {
    pub chain: Option<ChainSpec>,
    pub venues: Vec<VenueSpec>,
}

/// What a reload changes, each list in id order.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ManifestDiff {
    /// Tasks only in the old manifest.
    pub stop: Vec<TaskId>,
    /// Tasks only in the new one.
    pub start: Vec<TaskId>,
    /// Tasks in both whose input differs.
    pub restart: Vec<TaskId>,
    /// Whether the hand fees differ.
    pub fees: bool,
    /// Whether the retention rules differ.
    pub retention: bool,
}

/// The ingest tasks a manifest leads to, by id. A venue with no chain (an
/// exchange) is its own task, `ingest:<venue id>`; so is a venue on a
/// Solana chain, with its chain's specification, and each Solana chain
/// with a venue has one task more, `ingest:<chain name>`, which holds the
/// chain's stream. The venues on one EVM chain are one task,
/// `ingest:<chain name>`. Two tasks that would take one id, a chain named
/// like a venue with its own task, are the `Err`, naming the id.
pub fn ingest_inputs(manifest: &Manifest) -> Result<BTreeMap<TaskId, IngestInput>, TaskId> {
    let mut tasks = BTreeMap::new();
    // The chains' own tasks, an EVM chain's with its venues and a Solana
    // chain's with none, gathered before they are placed so a clash
    // between a chain and a venue is found whichever sorts first.
    let mut shared: BTreeMap<&ChainName, IngestInput> = BTreeMap::new();
    // The venues come in id order, so each shared list does too.
    for venue in manifest.venues.values() {
        let chain = venue
            .chain
            .as_ref()
            .and_then(|name| manifest.chains.get(name));
        match chain {
            Some(spec) if spec.kind == ChainKind::Evm => {
                shared
                    .entry(&spec.name)
                    .or_insert_with(|| IngestInput {
                        chain: Some(spec.clone()),
                        venues: Vec::new(),
                    })
                    .venues
                    .push(venue.clone());
            }
            // An exchange, a Solana venue, or a chain validation would
            // have refused: the venue's own task.
            _ => {
                if let Some(spec) = chain {
                    shared.entry(&spec.name).or_insert_with(|| IngestInput {
                        chain: Some(spec.clone()),
                        venues: Vec::new(),
                    });
                }
                place(
                    &mut tasks,
                    TaskId::ingest_venue(&venue.id),
                    IngestInput {
                        chain: chain.cloned(),
                        venues: vec![venue.clone()],
                    },
                )?
            }
        }
    }
    for (name, input) in shared {
        place(&mut tasks, TaskId::ingest_chain(name), input)?;
    }
    Ok(tasks)
}

fn place(
    tasks: &mut BTreeMap<TaskId, IngestInput>,
    id: TaskId,
    input: IngestInput,
) -> Result<(), TaskId> {
    match tasks.entry(id) {
        Entry::Vacant(slot) => {
            slot.insert(input);
            Ok(())
        }
        Entry::Occupied(slot) => Err(slot.key().clone()),
    }
}

/// What changes between `old` and `new`: a task in both with equal input
/// is untouched. The revision and the rows left out are part of no input,
/// so a change only to them restarts nothing. A clash in either manifest
/// is the `Err`, as for [`ingest_inputs`].
pub fn diff(old: &Manifest, new: &Manifest) -> Result<ManifestDiff, TaskId> {
    let before = ingest_inputs(old)?;
    let after = ingest_inputs(new)?;
    let mut diff = ManifestDiff {
        fees: old.fees != new.fees,
        retention: old.retention != new.retention,
        ..ManifestDiff::default()
    };
    for (id, input) in &before {
        match after.get(id) {
            None => diff.stop.push(id.clone()),
            Some(next) if next != input => diff.restart.push(id.clone()),
            Some(_) => {}
        }
    }
    diff.start = after
        .keys()
        .filter(|id| !before.contains_key(*id))
        .cloned()
        .collect();
    Ok(diff)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::manifest::{DataFee, HandFee, Keep, LeftOut, RetentionRule, Table};
    use crate::model::{AssetId, Exchange, FeeRate, UnixMicros, VenueId};
    use crate::supervisor::TaskKind;

    fn id(text: &str) -> TaskId {
        TaskId::new(TaskKind::Ingest, Some(text)).unwrap()
    }

    fn chain(name: &str, kind: ChainKind) -> ChainSpec {
        ChainSpec {
            name: ChainName::parse(name).unwrap(),
            kind,
            chain_id: Some(8453),
            confirmations: 3,
            undo_depth: 64,
            poll_secs: None,
            data_fee: DataFee::OpStack,
            gas_asset: AssetId::parse("ETH").unwrap(),
        }
    }

    fn venue(venue_id: &str, exchange: Exchange, chain: Option<&str>) -> VenueSpec {
        VenueSpec {
            id: VenueId::parse(venue_id).unwrap(),
            exchange,
            chain: chain.map(|name| ChainName::parse(name).unwrap()),
            contracts: BTreeMap::new(),
            depth: None,
            reconcile_secs: None,
            // No market: the comparison never reads one apart from the
            // venue's equality.
            markets: Vec::new(),
        }
    }

    fn with_chain(manifest: &mut Manifest, spec: ChainSpec) {
        manifest.chains.insert(spec.name.clone(), spec);
    }

    fn with_venue(manifest: &mut Manifest, spec: VenueSpec) {
        manifest.venues.insert(spec.id.clone(), spec);
    }

    /// Kraken, two venues sharing the EVM chain `base` and one on the
    /// Solana chain `solana`.
    fn manifest() -> Manifest {
        let mut m = Manifest::for_test();
        with_chain(&mut m, chain("base", ChainKind::Evm));
        with_chain(&mut m, chain("solana", ChainKind::Solana));
        with_venue(&mut m, venue("kraken", Exchange::Kraken, None));
        with_venue(
            &mut m,
            venue("aerodrome-base", Exchange::Aerodrome, Some("base")),
        );
        with_venue(
            &mut m,
            venue("uniswap-v3-base", Exchange::UniswapV3, Some("base")),
        );
        with_venue(&mut m, venue("orca-solana", Exchange::Orca, Some("solana")));
        m
    }

    fn ids(list: &[TaskId]) -> Vec<&str> {
        list.iter().map(TaskId::as_str).collect()
    }

    #[test]
    fn an_evm_chains_venues_share_one_task_and_the_rest_are_their_own() {
        let m = manifest();
        let tasks = ingest_inputs(&m).unwrap();
        let names: Vec<&str> = tasks.keys().map(TaskId::as_str).collect();
        assert_eq!(
            names,
            [
                "ingest:base",
                "ingest:kraken",
                "ingest:orca-solana",
                "ingest:solana"
            ]
        );
        let base = &tasks[&id("base")];
        assert_eq!(base.chain.as_ref().unwrap().name.as_str(), "base");
        let venues: Vec<&str> = base.venues.iter().map(|v| v.id.as_str()).collect();
        assert_eq!(venues, ["aerodrome-base", "uniswap-v3-base"], "id order");
        let solana = &tasks[&id("orca-solana")];
        assert_eq!(solana.chain.as_ref().unwrap().kind, ChainKind::Solana);
        assert_eq!(solana.venues.len(), 1);
        let stream = &tasks[&id("solana")];
        assert_eq!(stream.chain, solana.chain);
        assert!(stream.venues.is_empty(), "the chain's stream alone");
        let kraken = &tasks[&id("kraken")];
        assert_eq!(kraken.chain, None);
    }

    #[test]
    fn an_unchanged_manifest_changes_nothing() {
        assert_eq!(
            diff(&manifest(), &manifest()).unwrap(),
            ManifestDiff::default()
        );
    }

    #[test]
    fn a_changed_exchange_venue_restarts_its_task_alone() {
        let mut new = manifest();
        new.venues
            .get_mut(&VenueId::parse("kraken").unwrap())
            .unwrap()
            .depth = Some(25);
        let d = diff(&manifest(), &new).unwrap();
        assert_eq!(ids(&d.restart), ["ingest:kraken"]);
        assert!(d.stop.is_empty() && d.start.is_empty());
    }

    #[test]
    fn a_venue_added_to_or_removed_from_an_evm_chain_restarts_the_chain() {
        let mut more = manifest();
        with_venue(
            &mut more,
            venue("uniswap-v4-base", Exchange::UniswapV4, Some("base")),
        );
        let d = diff(&manifest(), &more).unwrap();
        assert_eq!(ids(&d.restart), ["ingest:base"]);
        assert!(d.stop.is_empty() && d.start.is_empty());

        let mut fewer = manifest();
        fewer
            .venues
            .remove(&VenueId::parse("aerodrome-base").unwrap());
        let d = diff(&manifest(), &fewer).unwrap();
        assert_eq!(ids(&d.restart), ["ingest:base"]);

        // The chain's last venue gone: the chain's task stops.
        fewer
            .venues
            .remove(&VenueId::parse("uniswap-v3-base").unwrap());
        let d = diff(&manifest(), &fewer).unwrap();
        assert_eq!(ids(&d.stop), ["ingest:base"]);
        assert!(d.restart.is_empty());
        // And back again, it starts.
        let d = diff(&fewer, &manifest()).unwrap();
        assert_eq!(ids(&d.start), ["ingest:base"]);
    }

    #[test]
    fn a_chains_own_row_changed_restarts_every_task_on_it() {
        let mut new = manifest();
        let base = ChainName::parse("base").unwrap();
        new.chains.get_mut(&base).unwrap().confirmations = 5;
        let solana = ChainName::parse("solana").unwrap();
        new.chains.get_mut(&solana).unwrap().undo_depth = 32;
        let d = diff(&manifest(), &new).unwrap();
        assert_eq!(
            ids(&d.restart),
            ["ingest:base", "ingest:orca-solana", "ingest:solana"]
        );
    }

    #[test]
    fn a_solana_venue_is_its_own_task_beside_its_chains() {
        let mut new = manifest();
        with_chain(&mut new, chain("devnet", ChainKind::Solana));
        with_venue(
            &mut new,
            venue("orca-devnet", Exchange::Orca, Some("devnet")),
        );
        let d = diff(&manifest(), &new).unwrap();
        assert_eq!(ids(&d.start), ["ingest:devnet", "ingest:orca-devnet"]);
        assert!(d.restart.is_empty(), "the other Solana venue is untouched");

        // A second venue on a chain leaves the chain's stream alone.
        let mut more = new.clone();
        with_venue(
            &mut more,
            venue("uniswap-v3-devnet", Exchange::UniswapV3, Some("devnet")),
        );
        let d = diff(&new, &more).unwrap();
        assert_eq!(ids(&d.start), ["ingest:uniswap-v3-devnet"]);
        assert!(d.restart.is_empty() && d.stop.is_empty());
    }

    #[test]
    fn a_fee_or_retention_change_restarts_no_task() {
        let mut fees = manifest();
        fees.fees.push(HandFee {
            venue: VenueId::parse("kraken").unwrap(),
            market: None,
            taker: FeeRate::from_ppb(2_600_000).unwrap(),
            created_at: UnixMicros(1),
        });
        let d = diff(&manifest(), &fees).unwrap();
        assert_eq!(
            d,
            ManifestDiff {
                fees: true,
                ..ManifestDiff::default()
            }
        );

        let mut retention = manifest();
        retention.retention.push(RetentionRule {
            venue: None,
            after_days: 7,
            keep: Keep::None,
        });
        let d = diff(&manifest(), &retention).unwrap();
        assert_eq!(
            d,
            ManifestDiff {
                retention: true,
                ..ManifestDiff::default()
            }
        );
    }

    #[test]
    fn a_revision_or_left_out_change_restarts_nothing() {
        let mut new = manifest();
        new.revision = 42;
        new.left_out.push(LeftOut {
            table: Table::Fee,
            key: "nowhere".to_owned(),
        });
        assert_eq!(diff(&manifest(), &new).unwrap(), ManifestDiff::default());
    }

    #[test]
    fn a_chain_named_like_an_exchange_venue_is_a_clash() {
        let mut m = manifest();
        with_chain(&mut m, chain("kraken", ChainKind::Evm));
        with_venue(
            &mut m,
            venue("aerodrome-kraken", Exchange::Aerodrome, Some("kraken")),
        );
        assert_eq!(ingest_inputs(&m).unwrap_err(), id("kraken"));
        assert_eq!(diff(&manifest(), &m).unwrap_err(), id("kraken"));
        assert_eq!(diff(&m, &manifest()).unwrap_err(), id("kraken"));
    }
}
