//! The trait every venue's adapter implements.

use std::future::Future;

use super::AdapterError;
use crate::supervisor::task::TaskContext;

/// One venue's adapter: a single function that runs until it is told to
/// stop. It has no `venue()` and no `markets()`, since the supervisor has
/// both from the manifest.
///
/// The contract `run` keeps:
///
/// - It connects, loads each market's copy, follows the venue's updates
///   and rebuilds a copy when it can no longer follow.
/// - It returns only when told to stop (`Ok(())`) or on an error it cannot
///   recover from.
/// - Once `ctx.stop` has fired, it returns `Ok(())` within the deadline the
///   runtime gives.
/// - While it runs, it is the only writer of its markets' state.
///
/// Placing orders is not part of this trait.
pub trait Adapter: Send + 'static {
    /// Runs the adapter until it is told to stop or fails for good.
    fn run(self, ctx: TaskContext) -> impl Future<Output = Result<(), AdapterError>> + Send;
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::supervisor::task::fake;

    /// An adapter that does nothing but wait for its stop.
    struct Idle;

    impl Adapter for Idle {
        async fn run(self, ctx: TaskContext) -> Result<(), AdapterError> {
            ctx.stop.wait().await;
            Ok(())
        }
    }

    #[tokio::test]
    async fn a_do_nothing_adapter_returns_ok_once_its_stop_fires() {
        let ctx = fake::context();
        let stop = ctx.stop.clone();
        let running = tokio::spawn(Idle.run(ctx));
        tokio::task::yield_now().await;
        assert!(!running.is_finished());
        fake::set(&stop);
        assert_eq!(running.await.ok(), Some(Ok(())));
    }
}
