//! The HTTP half of the Solana chain client: JSON-RPC reads over the RPC
//! list's HTTP side, failing over through the list's cursor, under one rate
//! limit per provider host (`docs/node/solana.md`, "The Solana RPC
//! client"). Account reads for a sync ([`SolanaRpc::read_accounts`]), the
//! three finalized history reads, and the probe that checks an entry serves
//! the history back to a program's first transaction. The fixture capture's
//! two calls, a read no older than a slot and a simulated transaction, are
//! beside them (`simulate`).
//!
//! Beside it, the Geyser stream's pure layer, with no network code: the
//! types a subscriber is handed (`events`), and the request merge and the
//! update routing of the one shared subscription (`subscribe`). On top of
//! it, the task that holds the stream and the handle its users subscribe
//! through (`client`).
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

pub mod client;
pub mod events;
mod limit;
mod parse;
mod probe;
mod rpc;
mod simulate;
pub mod subscribe;
#[cfg(test)]
mod tests;

use std::fmt;

use crate::manifest::Address;
use crate::model::UnixMicros;

pub use probe::{probe, Verdict};
pub use rpc::{SolanaRpc, MAX_ACCOUNTS};
pub use simulate::{Refusal, Simulated};

/// A transaction's signature, the 64 bytes its base58 text decodes to.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Signature(pub [u8; 64]);

impl Signature {
    /// The signature `text` spells, or `None` for anything but base58 of
    /// exactly 64 bytes.
    pub fn parse(text: &str) -> Option<Signature> {
        // No 64 bytes need more than 88 digits; longer text costs the
        // decode for nothing.
        if text.len() > 88 {
            return None;
        }
        let bytes = bs58::decode(text).into_vec().ok()?;
        bytes.try_into().ok().map(Signature)
    }
}

impl fmt::Display for Signature {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&bs58::encode(self.0).into_string())
    }
}

/// One account as read: its owner, lamports and whole data.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Account {
    pub owner: Address,
    pub lamports: u64,
    pub data: Vec<u8>,
}

/// The accounts one read returned, in the order asked for, each present or
/// absent, and the one slot they were all read at.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AccountsRead {
    pub slot: u64,
    pub accounts: Vec<(Address, Option<Account>)>,
}

/// Where a listing of signatures continues from: the last one returned
/// and its slot. The client stores none; a caller keeps its own.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Position {
    pub slot: u64,
    pub signature: Signature,
}

/// One signature of a listing, and whether its transaction failed.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Listed {
    pub slot: u64,
    pub signature: Signature,
    pub failed: bool,
}

/// One page of an address's signatures, newest first, and the position the
/// next page continues from: `None` once a page comes back short, so the
/// oldest is on it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SignaturePage {
    pub listed: Vec<Listed>,
    pub next: Option<Position>,
}

/// How much of a block to read.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Detail {
    /// Its ordered signature list.
    Signatures,
    /// Its every transaction, as [`ChainTx`].
    Full,
}

/// A block read by slot: a skipped slot is a real absence.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum BlockRead {
    Skipped,
    Block(Block),
}

/// A block, as much of it as the [`Detail`] asked for.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Block {
    pub slot: u64,
    pub parent: u64,
    /// The block's time, in Unix seconds, when the node knows it.
    pub time: Option<i64>,
    pub body: BlockBody,
}

/// A block's transactions, in block order.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum BlockBody {
    Signatures(Vec<Signature>),
    Full(Vec<ChainTx>),
}

/// One transaction, in the shape the Geyser stream gives it too: the slot,
/// its place in the block where known, the signature, whether it failed,
/// the message, the meta and, from the stream, the receive time.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ChainTx {
    pub slot: u64,
    /// Its place in the block: known from a block read, not from a read by
    /// signature.
    pub index: Option<u32>,
    pub signature: Signature,
    pub failed: bool,
    pub message: TxMessage,
    pub meta: TxMeta,
    /// When the stream delivered it; `None` from a JSON-RPC read, which
    /// reads the past.
    pub received: Option<UnixMicros>,
}

/// A transaction's message: every account it names, the static keys and
/// then those its lookup tables loaded (writable, then read-only), and its
/// instructions, which index into that list.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TxMessage {
    pub accounts: Vec<Address>,
    pub instructions: Vec<Instruction>,
}

/// One instruction: the program's and each account's place in the
/// message's account list, and its data.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Instruction {
    pub program: u8,
    pub accounts: Vec<u8>,
    pub data: Vec<u8>,
}

/// A transaction's meta: its fee, its log, the instructions each top-level
/// one called, and the balance changes.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TxMeta {
    pub fee: u64,
    pub logs: Vec<String>,
    pub inner: Vec<Inner>,
    pub pre_balances: Vec<u64>,
    pub post_balances: Vec<u64>,
    pub pre_tokens: Vec<TokenBalance>,
    pub post_tokens: Vec<TokenBalance>,
}

/// The instructions the top-level instruction at `index` called.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Inner {
    pub index: u8,
    pub instructions: Vec<Instruction>,
}

/// A token account's balance before or after a transaction: the account's
/// place in the message, the mint, the owner when known, and the raw
/// amount.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TokenBalance {
    pub account: u8,
    pub mint: Address,
    pub owner: Option<Address>,
    pub amount: u64,
}

/// The most characters of a provider's own text a line carries.
const TAME_CHARS: usize = 200;

/// A provider's text made fit for a log line: control characters and
/// quotes escaped, so it cannot forge a line, and cut at 200 characters.
pub(crate) fn tame(text: &str) -> String {
    let mut out: String = text
        .chars()
        .take(TAME_CHARS)
        .collect::<String>()
        .escape_debug()
        .collect();
    if text.chars().nth(TAME_CHARS).is_some() {
        out.push('…');
    }
    out
}

/// Why a read returned nothing.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RpcError {
    /// The caller asked for what the client never sends: more than 100
    /// accounts, a page of 0 or over 1,000, or an address that is not a
    /// Solana one.
    Caller(&'static str),
    /// The provider answered with a JSON-RPC error; the cursor stays.
    Answered { code: i64, message: String },
    /// The provider answered an HTTP status that is neither success nor a
    /// failover cause; the cursor stays.
    Status(u16),
    /// The answer did not have the method's shape; the cursor stays.
    Malformed(String),
    /// A backfill read was answered with rate limits until it gave up
    /// waiting, on the one entry.
    RateLimited,
    /// Every entry of the round failed; the next read starts a new round
    /// at entry 1.
    AllFailed,
}

impl fmt::Display for RpcError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            RpcError::Caller(what) => write!(f, "refused: {what}"),
            RpcError::Answered { code, message } => write!(f, "error {code}: {message}"),
            RpcError::Status(status) => write!(f, "HTTP {status}"),
            RpcError::Malformed(what) => write!(f, "malformed answer: {}", tame(what)),
            RpcError::RateLimited => f.write_str("rate limited until the wait ran out"),
            RpcError::AllFailed => f.write_str("every endpoint failed"),
        }
    }
}
