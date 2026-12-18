//! The cost board: the one place the node's current fees and chain costs
//! are held, and the writers that change them (`docs/node/manifest.md`, "The cost
//! board").

mod board;

#[expect(unused_imports, reason = "used by the fee and chain tasks")]
pub use board::{CostBoard, FeeReading};
