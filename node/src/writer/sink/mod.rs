//! The `Sink` trait the writer sends batches through, its error, the
//! PostgreSQL sink the writer runs with, a counting sink for tests, and, in
//! tests only, a scripted sink. See `docs/node/writer.md`, "The sinks".

#[cfg(test)]
mod counting;
pub mod postgres;
#[cfg(test)]
pub mod scripted;
#[cfg(test)]
mod tests;

use std::fmt;
use std::future::Future;

#[cfg(test)]
pub use counting::CountingSink;

use crate::records::Stamped;

/// A store the writer sends batches of records to. The writer is generic
/// over it; nothing boxes it.
///
/// What `write` means:
///
/// - `Ok` means stored: every record of the batch is in the store, and
///   would survive the node dying, before `write` returns.
/// - `Unavailable`: the store could not be reached, timed out, or refused
///   the login; the batch may or may not have been stored, and the caller
///   sends the same batch again.
/// - `Rejected`: the store was reached and refused the batch's content;
///   none of the batch was stored, and sending it again cannot help.
/// - A sink that cannot tell which answers `Unavailable`.
/// - The text is for the log only; the caller never reads it.
/// - Building a sink cannot fail and reaches for nothing: it connects
///   inside `write`, and a connection it cannot make is `Unavailable`.
/// - A sink closes what it holds when it is dropped.
///
/// What the writer promises a sink:
///
/// - One caller: `write` is never called while an earlier call is running.
/// - Records taken from the queue arrive in rising `seq`, inside a batch
///   and from one batch to the next, though not every number arrives.
/// - A gap record is the one exception to that order, and arrives alone as
///   a batch of one.
/// - A batch is never empty, holds at most 1,000 records, and is at most
///   4 MB unless it is one oversized record.
/// - Every record a sink ever sees carries the same `run`.
/// - After `Unavailable` or a cancelled `write`, the next call is the same
///   batch, unchanged.
/// - A `write` may be cancelled at any point where it waits.
/// - A sink serves one run of the writer task: a failed writer's sink is
///   dropped and a new one is built.
///
/// What a sink owes:
///
/// - All or nothing: after `Rejected` none of the batch is stored, and
///   after `Ok` all of it.
/// - A repeated batch is harmless: `(run, seq)` is the key, and a record
///   already stored is success, never `Rejected`.
/// - It fetches its own credentials each time it opens a connection.
/// - It never blocks a thread: every wait is an async one.
/// - It survives a cancel: after a dropped `write` it takes the next call.
pub trait Sink: Send + 'static {
    /// Store one batch, all or nothing. An implementation writes it as
    /// `async fn write`; the declared `Send` lets the writer run on a
    /// spawned task.
    fn write(&mut self, batch: &[Stamped]) -> impl Future<Output = Result<(), SinkError>> + Send;
}

/// Why a `write` did not store its batch. The text is for the log only.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SinkError {
    /// The store could not be reached, timed out, or refused the login;
    /// the batch may or may not have been stored.
    Unavailable(String),
    /// The store refused the batch's content; none of it was stored.
    Rejected(String),
}

impl fmt::Display for SinkError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SinkError::Unavailable(text) => write!(f, "storage unavailable: {text}"),
            SinkError::Rejected(text) => write!(f, "batch rejected: {text}"),
        }
    }
}

impl std::error::Error for SinkError {}
