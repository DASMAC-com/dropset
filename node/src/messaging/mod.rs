//! How the node's modules message each other: by design they send
//! messages rather than call each other.
//! The kinds of message, and every topic and command with its owner, are
//! in `docs/node/supervisor.md` → "Topics and commands".

pub mod commands;
pub mod topic;
pub mod topics;

pub use topic::{topic, Closed, Publisher, Reader};
pub use topics::Topics;
