//! From an ingest task's input to the task: the one place that knows which
//! exchange has an adapter. The start and every manifest reload build their
//! ingest tasks through it (`docs/node/manifest.md`, "The reload").

use crate::manifest::IngestInput;
use crate::supervisor::task::TaskSpec;
use crate::supervisor::TaskId;

/// The task `id` runs for `input`, or `None` when no adapter is built for
/// its exchange: today every exchange. Each adapter's build adds its own.
pub fn ingest_spec(_id: &TaskId, _input: &IngestInput) -> Option<TaskSpec> {
    None
}
