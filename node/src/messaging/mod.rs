//! How the node's modules message each other: they never call each other.
//! The kinds of message, and every topic and command with its owner, are
//! in `docs/node.md` → "Topics and commands".

pub mod topic;
pub mod topics;

pub use topic::{topic, Closed, Publisher, Reader};
pub use topics::Topics;
