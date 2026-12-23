//! From an ingest task's input to the task. The start and every manifest
//! reload build their ingest tasks through it (`docs/node/manifest.md`,
//! "The reload"); which exchange has an adapter is `venues::factory`'s.

use crate::manifest::IngestInput;
use crate::records::RecordSender;
use crate::supervisor::task::TaskSpec;
use crate::supervisor::TaskId;
use crate::venues;

/// The task `id` runs for `input`, its records sent through `records`, or
/// `None` when no adapter is built for its exchange: today every exchange.
pub fn ingest_spec(id: &TaskId, input: &IngestInput, records: &RecordSender) -> Option<TaskSpec> {
    venues::spec(id, input, records, venues::factory)
}
