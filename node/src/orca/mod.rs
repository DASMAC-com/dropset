//! Orca's Whirlpool accounts, as plain values: the decoders for the
//! accounts a pool's copy is built from, the addresses derived under the
//! venue's `program`, the clock and mint reads every pool shares, the tick
//! arrays a pool's copy holds and hands to a quote, and the pool's copy
//! itself. No value here opens a socket, runs a task or reads the system
//! time; the adapter that feeds them is built on top.
//!
//! The account set, per pool: the pool account; its tick arrays; the
//! oracle, only when the pool has an adaptive fee; the two mints. Per
//! chain: the clock. Vaults, the config, fee tiers and positions are not
//! read. A failed decode is a `DecodeError`, which the adapter turns into
//! `InvalidMessage`; no input may panic.
//!
//! The same rules as the model hold: no floating point, and nothing may
//! panic or lose a value quietly. A test panics to fail, so the root
//! `clippy.toml` allows it the common panicking forms.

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

pub mod accounts;
pub mod arrays;
#[cfg(test)]
pub mod captured;
pub mod chain;
pub mod snapshot;

use std::fmt;

/// The program's `TickArraySequenceInvalidIndex` error: a swap ran past the
/// three tick arrays it was given.
pub const OUT_OF_ARRAYS: u64 = 6038;

/// The kind of account a decode was for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AccountKind {
    /// A Whirlpool pool account.
    Pool,
    /// A tick array, either layout.
    TickArray,
    /// A pool's adaptive-fee oracle.
    Oracle,
    /// The chain's clock sysvar.
    Clock,
    /// A token mint.
    Mint,
}

/// Why an account's bytes were refused.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum DecodeReason {
    /// Shorter than the account's discriminator or its fixed length.
    Short,
    /// The leading bytes name another kind of account.
    Discriminator,
    /// The decoder refused the bytes; its own message.
    Layout(String),
    /// A pool with a tick spacing of zero, which the core crate's
    /// tick-array math divides by.
    ZeroTickSpacing,
    /// A pool whose current tick lies outside the range the program can
    /// reach, where the core crate's tick-array math would overflow.
    TickOutOfBounds,
    /// A mint owned by neither token program.
    Owner,
}

/// A refused account: which kind, and why.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DecodeError {
    /// The kind of account the bytes were read as.
    pub kind: AccountKind,
    /// Why they were refused.
    pub reason: DecodeReason,
}

impl DecodeError {
    fn new(kind: AccountKind, reason: DecodeReason) -> DecodeError {
        DecodeError { kind, reason }
    }
}

impl fmt::Display for DecodeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let kind = match self.kind {
            AccountKind::Pool => "pool",
            AccountKind::TickArray => "tick array",
            AccountKind::Oracle => "oracle",
            AccountKind::Clock => "clock",
            AccountKind::Mint => "mint",
        };
        match &self.reason {
            DecodeReason::Short => write!(f, "orca {kind}: too short"),
            DecodeReason::Discriminator => {
                write!(f, "orca {kind}: another account's discriminator")
            }
            DecodeReason::Layout(message) => write!(f, "orca {kind}: {message}"),
            DecodeReason::ZeroTickSpacing => write!(f, "orca {kind}: a tick spacing of zero"),
            DecodeReason::TickOutOfBounds => {
                write!(f, "orca {kind}: the current tick is out of bounds")
            }
            DecodeReason::Owner => write!(f, "orca {kind}: owned by neither token program"),
        }
    }
}

impl std::error::Error for DecodeError {}

/// In a test: whether a decode gave a value or refused as `kind`, so a
/// random-input test checks every result rather than dropping it.
#[cfg(test)]
fn gave_value_or<T>(result: &Result<T, DecodeError>, kind: AccountKind) -> bool {
    result.as_ref().err().is_none_or(|error| error.kind == kind)
}
