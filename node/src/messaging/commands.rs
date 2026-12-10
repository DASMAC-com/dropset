//! Commands and replies: how one module asks one other to act. The
//! sender puts a command in the receiver's inbox, a bounded queue with one
//! receiver; a full inbox refuses the sender at once and never makes it
//! wait. A reply is the answer to one command, once, to the one who asked,
//! asked for by putting a [`Reply`] inside the command. Which commands
//! exist, their fields and each inbox's capacity belong to the design
//! that owns the inbox.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use tokio::sync::{mpsc, oneshot, Mutex};
use tokio::time::Instant;

/// A new inbox holding at most `capacity` commands, and its first
/// sender. The runtime is to call this once per inbox, at start, and give
/// a clone of the sender only to the tasks named for it. There is no
/// default capacity: the design that owns the inbox names it.
///
/// # Panics
///
/// When `capacity` is zero.
pub fn commands<C>(capacity: usize) -> (Sender<C>, Inbox<C>) {
    assert!(capacity > 0, "an inbox holds at least one command");
    let (sender, receiver) = mpsc::channel(capacity);
    let totals = Arc::new(Totals::default());
    let inbox = Inbox {
        shared: Arc::new(Shared {
            receiver: Mutex::new(receiver),
            totals: Arc::clone(&totals),
        }),
    };
    (Sender { sender, totals }, inbox)
}

/// The totals every sender and the inbox share. Never reset.
#[derive(Debug, Default)]
struct Totals {
    sent: AtomicU64,
    refused: AtomicU64,
    /// Taken out by `next` or `empty`; the depth is `sent` less this.
    taken: AtomicU64,
}

/// How a task puts commands in one inbox. Cheap to clone; every clone
/// sends to the same inbox.
#[derive(Debug)]
pub struct Sender<C> {
    sender: mpsc::Sender<Received<C>>,
    totals: Arc<Totals>,
}

impl<C> Clone for Sender<C> {
    fn clone(&self) -> Self {
        Self {
            sender: self.sender.clone(),
            totals: Arc::clone(&self.totals),
        }
    }
}

impl<C> Sender<C> {
    /// Puts `command` in the inbox, stamped with the time now. Never
    /// waits: `Ok` means the inbox holds it. A full or closed inbox hands
    /// the command back, and nothing retries it for the sender.
    pub fn send(&self, command: C) -> Result<(), Refused<C>> {
        let received = Received {
            command,
            sent: Instant::now(),
        };
        match self.sender.try_send(received) {
            Ok(()) => {
                self.totals.sent.fetch_add(1, Ordering::Relaxed);
                Ok(())
            }
            Err(error) => {
                self.totals.refused.fetch_add(1, Ordering::Relaxed);
                let (received, why) = match error {
                    mpsc::error::TrySendError::Full(received) => (received, Why::Full),
                    mpsc::error::TrySendError::Closed(received) => (received, Why::Closed),
                };
                Err(Refused {
                    command: received.command,
                    why,
                })
            }
        }
    }
}

/// A command the inbox would not take, handed back to its sender.
#[derive(Debug)]
pub struct Refused<C> {
    pub command: C,
    pub why: Why,
}

/// Why an inbox refused a command.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Why {
    /// The inbox already holds its capacity.
    Full,
    /// The inbox is gone, so nothing will ever read the command.
    Closed,
}

/// The receiving end of one inbox. The runtime is to own it for the
/// node's whole run and lend it to each run of the receiving task, so it
/// outlives a run that fails.
#[derive(Debug)]
pub struct Inbox<C> {
    shared: Arc<Shared<C>>,
}

#[derive(Debug)]
struct Shared<C> {
    /// Locked while a run waits in `next`, so one reader takes at a time.
    receiver: Mutex<mpsc::Receiver<Received<C>>>,
    totals: Arc<Totals>,
}

impl<C> Inbox<C> {
    /// The inbox for one run of the receiving task. Only the runtime is
    /// to lend it, and to one run at a time: a second handle reading at
    /// once waits on the first rather than being refused.
    pub fn lend(&self) -> Inbox<C> {
        Inbox {
            shared: Arc::clone(&self.shared),
        }
    }

    /// The next command, in the order they were sent, with the time it
    /// was sent, so a receiver can refuse a stale one. `None` once every
    /// sender is gone and the inbox is empty.
    pub async fn next(&mut self) -> Option<Received<C>> {
        let received = self.shared.receiver.lock().await.recv().await;
        if received.is_some() {
            self.shared.totals.taken.fetch_add(1, Ordering::Relaxed);
        }
        received
    }

    /// Drops every command the inbox holds, and any sent while it runs,
    /// and returns how many. The
    /// runtime is to call this once a run of the receiving task has
    /// finished, so a restarted receiver never acts on a command from
    /// before it failed; each dropped command's `Reply` wakes its asker
    /// with [`NoReply::Dropped`]. Called while a run still waits in
    /// `next`, it waits for that run to take a command first, so the
    /// run's task must have finished (joined, not only aborted).
    pub async fn empty(&self) -> u64 {
        let mut receiver = self.shared.receiver.lock().await;
        let mut emptied = 0;
        while receiver.try_recv().is_ok() {
            emptied += 1;
        }
        self.shared
            .totals
            .taken
            .fetch_add(emptied, Ordering::Relaxed);
        emptied
    }

    /// The inbox's totals and its depth now.
    pub fn counts(&self) -> Counts {
        let totals = &self.shared.totals;
        let sent = totals.sent.load(Ordering::Relaxed);
        let taken = totals.taken.load(Ordering::Relaxed);
        Counts {
            sent,
            refused: totals.refused.load(Ordering::Relaxed),
            // A command can be taken before its send is counted, so
            // `taken` can briefly pass `sent`; the subtraction saturates.
            depth: sent.saturating_sub(taken),
        }
    }
}

/// What an inbox reports: two totals never reset, and its depth.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Counts {
    /// Commands the inbox took.
    pub sent: u64,
    /// Commands it refused, full or closed.
    pub refused: u64,
    /// Commands it holds now.
    pub depth: u64,
}

/// A command as the receiver takes it.
#[derive(Debug)]
pub struct Received<C> {
    pub command: C,
    /// When `send` took it.
    pub sent: Instant,
}

/// A new reply: the [`Reply`] goes inside the command, and the asker
/// keeps the [`Pending`]. A command with no `Reply` wants no answer.
pub fn reply<R>() -> (Reply<R>, Pending<R>) {
    let (sender, receiver) = oneshot::channel();
    (Reply(sender), Pending(receiver))
}

/// The receiver's handle for answering one command. Dropping it
/// unanswered wakes the asker at once with [`NoReply::Dropped`].
#[must_use = "an unanswered reply wakes its asker with `NoReply::Dropped`"]
#[derive(Debug)]
pub struct Reply<R>(oneshot::Sender<R>);

impl<R> Reply<R> {
    /// Answers the command. Never waits, and is not an error when the
    /// asker has gone.
    pub fn send(self, answer: R) {
        // The asker gave up or timed out; the answer has no one to read it.
        let _ = self.0.send(answer);
    }
}

/// The asker's handle for the answer to one command.
#[derive(Debug)]
pub struct Pending<R>(oneshot::Receiver<R>);

impl<R> Pending<R> {
    /// Waits for the answer until `deadline`. There is no wait without
    /// one.
    pub async fn wait(self, deadline: Instant) -> Result<R, NoReply> {
        match tokio::time::timeout_at(deadline, self.0).await {
            Ok(Ok(answer)) => Ok(answer),
            Ok(Err(_)) => Err(NoReply::Dropped),
            Err(_) => Err(NoReply::TimedOut),
        }
    }
}

/// Why an asker got no answer.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NoReply {
    /// The `Reply` was dropped unanswered: the receiver ended, or its
    /// inbox was emptied.
    Dropped,
    /// The deadline passed first.
    TimedOut,
}

#[cfg(test)]
mod tests;
