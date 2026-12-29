//! The listening side of the EVM chain client, as plain values: the log
//! stream's types and the parser for one log message, the ordering check
//! a stream's logs pass, the height watch that tells a dead endpoint from
//! a halted chain, and the undo buffer that steps a market's state back
//! through a reorg (`docs/node/supervisor.md`, "The EVM chain client"). No value here
//! opens a socket or runs a task; the connection that feeds them is built
//! on top.
//!
//! The same rules as the model hold: nothing may panic or lose a value
//! quietly, so plain arithmetic that could overflow, every `as`
//! conversion and the panicking shortcuts are refused. A test panics to
//! fail, so the root `clippy.toml` allows it the common shortcuts.

#![forbid(clippy::float_arithmetic)]
#![deny(
    clippy::arithmetic_side_effects,
    clippy::as_conversions,
    clippy::expect_used,
    clippy::indexing_slicing,
    clippy::panic,
    clippy::todo,
    clippy::unimplemented,
    clippy::unreachable,
    clippy::unwrap_used
)]

mod height;
#[cfg(test)]
mod model_test;
mod order;
mod stream;
mod undo;

pub use height::{HeightVerdict, HeightWatch};
pub use order::StreamOrder;
pub use stream::{BlockRef, ChainLog, ChainStatus, LogEvent, LogFilter, LostCause};
pub use undo::{Entry, Rollback, UndoBuffer, UndoError};
