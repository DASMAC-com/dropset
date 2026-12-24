//! One provider host's rate limit, shared by every Solana caller that
//! reaches it. Requests are counted in windows of one second: at most the
//! limit in each, of which a backfill takes at most half, and only while
//! no live caller is waiting.

use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use tokio::time::Instant;

const WINDOW: Duration = Duration::from_secs(1);

/// Which of the two kinds of caller a request is for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Class {
    /// Account reads and costs: served first.
    Live,
    /// The history reads: at most half the limit, after every waiting live
    /// request.
    Backfill,
}

/// The counts in the current window.
#[derive(Debug)]
struct Window {
    start: Instant,
    total: u32,
    backfill: u32,
    /// Live requests waiting for room; a backfill yields while any is.
    live_waiting: u32,
}

/// One host's limit.
#[derive(Debug)]
pub struct Limit {
    rps: u32,
    window: Mutex<Window>,
}

/// Marks one live request as waiting for as long as it is held, so a
/// dropped wait never leaves the count high.
struct Waiting<'a>(&'a Limit);

impl Drop for Waiting<'_> {
    fn drop(&mut self) {
        let mut window = self.0.lock();
        window.live_waiting = window.live_waiting.saturating_sub(1);
    }
}

impl Limit {
    /// A limit of `rps` requests a second, at least 1.
    pub fn new(rps: u32) -> Limit {
        Limit {
            rps: rps.max(1),
            window: Mutex::new(Window {
                start: Instant::now(),
                total: 0,
                backfill: 0,
                live_waiting: 0,
            }),
        }
    }

    /// The window, whatever a panic elsewhere left it holding: its counts
    /// are plain numbers, never half written.
    fn lock(&self) -> MutexGuard<'_, Window> {
        self.window.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The most a backfill may take of one window: half, at least 1.
    fn backfill_share(&self) -> u32 {
        (self.rps / 2).max(1)
    }

    /// Waits until a request of `class` may be sent, and counts it.
    pub async fn take(&self, class: Class) {
        let mut waiting: Option<Waiting<'_>> = None;
        loop {
            let wake = {
                let mut window = self.lock();
                let now = Instant::now();
                if now.duration_since(window.start) >= WINDOW {
                    window.start = now;
                    window.total = 0;
                    window.backfill = 0;
                }
                let room = window.total < self.rps;
                let may = match class {
                    Class::Live => room,
                    Class::Backfill => {
                        room && window.backfill < self.backfill_share() && window.live_waiting == 0
                    }
                };
                if may {
                    window.total = window.total.saturating_add(1);
                    if class == Class::Backfill {
                        window.backfill = window.backfill.saturating_add(1);
                    }
                    drop(window);
                    drop(waiting);
                    return;
                }
                if class == Class::Live && waiting.is_none() {
                    window.live_waiting = window.live_waiting.saturating_add(1);
                    waiting = Some(Waiting(self));
                }
                window.start.checked_add(WINDOW).unwrap_or(now)
            };
            tokio::time::sleep_until(wake).await;
        }
    }
}
