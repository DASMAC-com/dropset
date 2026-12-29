//! From an ingest task's input to the task. The start and every manifest
//! reload build their ingest tasks through it (`docs/node/manifest.md`,
//! "The reload"); which exchange has an adapter is `venues::factory`'s.

use std::collections::BTreeMap;

use crate::manifest::{ChainKind, IngestInput};
use crate::records::RecordSender;
use crate::solana::client::SolanaClient;
use crate::supervisor::task::TaskSpec;
use crate::supervisor::TaskId;
use crate::venues;

/// Each Solana chain's client, by the chain's name: one per Geyser list.
pub type SolanaClients = BTreeMap<String, SolanaClient>;

/// The task `id` runs for `input`, its records sent through `records`, or
/// `None` when no adapter is built for its exchange: today every exchange.
/// A Solana chain's own task, an input with the chain and no venue, is its
/// client's in `solana`, or `None` when the chain has no Geyser list.
pub fn ingest_spec(
    id: &TaskId,
    input: &IngestInput,
    records: &RecordSender,
    solana: &SolanaClients,
) -> Option<TaskSpec> {
    if let (Some(chain), []) = (&input.chain, input.venues.as_slice()) {
        let client = solana.get(chain.name.as_str())?;
        return (chain.kind == ChainKind::Solana).then(|| client.spec(id.clone()));
    }
    venues::spec(id, input, records, venues::factory)
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use super::*;
    use crate::manifest::{ChainSpec, DataFee};
    use crate::model::{AssetId, ChainName, UnixMicros};
    use crate::records::drops::fake::Kept;
    use crate::solana::client::Timing;

    #[test]
    fn a_solana_chains_task_is_its_clients_and_needs_a_geyser_list() {
        let chain = ChainSpec {
            name: ChainName::parse("solana").unwrap(),
            kind: ChainKind::Solana,
            chain_id: None,
            confirmations: 0,
            undo_depth: 0,
            poll_secs: None,
            data_fee: DataFee::None,
            gas_asset: AssetId::parse("SOL").unwrap(),
        };
        let id = TaskId::ingest_chain(&chain.name);
        let input = IngestInput {
            chain: Some(chain),
            venues: Vec::new(),
        };
        let log = Arc::new(Kept::default());
        let (records, _queue) = crate::records::queue(1 << 20, UnixMicros(1), log.clone());
        let none = SolanaClients::new();
        assert!(ingest_spec(&id, &input, &records, &none).is_none());

        let list = "https://a.example/?x-token=K";
        let list = crate::secrets::parse_geyser("DROPSET_NODE_GEYSER_SOLANA", list).unwrap();
        let client = SolanaClient::new("solana", list, Timing::default(), log);
        let clients = SolanaClients::from([("solana".to_owned(), client)]);
        let spec = ingest_spec(&id, &input, &records, &clients).unwrap();
        assert_eq!(spec.id.as_str(), "ingest:solana");
        assert!(spec.markets.is_empty(), "it owns no market");
    }
}
