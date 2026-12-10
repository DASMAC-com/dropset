use std::time::Duration;

use tokio::time::{advance, Instant};

use super::*;

const SECOND: Duration = Duration::from_secs(1);

/// A command that asks for an answer.
#[derive(Debug)]
struct Ask(Reply<u32>);

#[tokio::test(start_paused = true)]
async fn send_does_not_wait_and_ok_means_the_inbox_holds_it() {
    // `send` is not `async`, so it cannot wait; what is left to test is
    // that `Ok` means the inbox holds the command.
    let (sender, inbox) = commands(1);

    assert!(sender.send(7_u32).is_ok());

    assert_eq!(inbox.counts().depth, 1);
}

#[tokio::test(start_paused = true)]
async fn a_full_inbox_refuses_and_hands_the_command_back() {
    let (sender, _inbox) = commands(1);
    sender.send(1_u32).unwrap();

    let refused = sender.send(2).unwrap_err();

    assert_eq!(refused.why, Why::Full);
    assert_eq!(refused.command, 2);
}

#[tokio::test(start_paused = true)]
async fn a_closed_inbox_refuses_and_hands_the_command_back() {
    let (sender, inbox) = commands(1);
    drop(inbox);

    let refused = sender.send(3_u32).unwrap_err();

    assert_eq!(refused.why, Why::Closed);
    assert_eq!(refused.command, 3);
}

#[tokio::test(start_paused = true)]
async fn next_returns_commands_in_order_with_the_time_each_was_sent() {
    let (sender, mut inbox) = commands(4);
    let first_at = Instant::now();
    sender.send("first").unwrap();
    advance(5 * SECOND).await;
    sender.clone().send("second").unwrap();

    let first = inbox.next().await.unwrap();
    let second = inbox.next().await.unwrap();

    assert_eq!((first.command, first.sent), ("first", first_at));
    assert_eq!(
        (second.command, second.sent),
        ("second", first_at + 5 * SECOND)
    );
}

#[tokio::test(start_paused = true)]
async fn next_ends_once_every_sender_is_gone_and_the_inbox_is_empty() {
    let (sender, mut inbox) = commands(1);
    sender.send(1_u32).unwrap();
    drop(sender);

    assert_eq!(inbox.next().await.unwrap().command, 1);
    assert!(inbox.next().await.is_none());
}

#[tokio::test(start_paused = true)]
async fn a_reply_reaches_its_asker() {
    let (reply, pending) = reply();

    reply.send(42_u32);

    assert_eq!(pending.wait(Instant::now() + SECOND).await, Ok(42));
}

#[tokio::test(start_paused = true)]
async fn a_reply_to_an_asker_that_has_gone_is_not_an_error() {
    let (reply, pending) = reply::<u32>();
    drop(pending);

    // Returns, without waiting or panicking.
    reply.send(42);
}

#[tokio::test(start_paused = true)]
async fn past_the_deadline_the_asker_gets_timed_out() {
    let (_reply, pending) = reply::<u32>();
    let deadline = Instant::now() + 3 * SECOND;

    assert_eq!(pending.wait(deadline).await, Err(NoReply::TimedOut));
    assert_eq!(Instant::now(), deadline);
}

#[tokio::test(start_paused = true)]
async fn a_reply_dropped_unanswered_wakes_the_asker_at_once() {
    let (reply, pending) = reply::<u32>();
    let asked_at = Instant::now();
    let asker = tokio::spawn(pending.wait(asked_at + 60 * SECOND));
    tokio::task::yield_now().await;

    drop(reply);

    assert_eq!(asker.await.unwrap(), Err(NoReply::Dropped));
    assert_eq!(Instant::now(), asked_at);
}

#[tokio::test(start_paused = true)]
async fn emptying_after_a_run_drops_its_commands_and_wakes_their_askers() {
    let (sender, inbox) = commands(4);
    let (old_reply, old_pending) = reply();
    sender.send(Ask(old_reply)).unwrap();
    // A run that fails before reading what it was sent.
    let lent = inbox.lend();
    let run = tokio::spawn(async move {
        let _lent = lent;
        panic!("the receiver failed");
    });
    assert!(run.await.is_err());

    assert_eq!(inbox.empty().await, 1);

    assert_eq!(
        old_pending.wait(Instant::now() + SECOND).await,
        Err(NoReply::Dropped)
    );
    // The restarted run sees only what was sent after the emptying.
    let (new_reply, new_pending) = reply();
    sender.send(Ask(new_reply)).unwrap();
    let mut restarted = inbox.lend();
    restarted.next().await.unwrap().command.0.send(9);
    assert_eq!(new_pending.wait(Instant::now() + SECOND).await, Ok(9));
    assert_eq!(inbox.counts().depth, 0);
}

#[tokio::test(start_paused = true)]
async fn a_run_that_fails_holding_a_command_wakes_its_asker_at_once() {
    let (sender, inbox) = commands(1);
    let (reply, pending) = reply::<u32>();
    sender.send(Ask(reply)).unwrap();
    let mut lent = inbox.lend();
    let run = tokio::spawn(async move {
        let _taken = lent.next().await;
        panic!("the receiver failed");
    });
    assert!(run.await.is_err());
    let asked_at = Instant::now();

    assert_eq!(
        pending.wait(asked_at + 60 * SECOND).await,
        Err(NoReply::Dropped)
    );
    assert_eq!(Instant::now(), asked_at);
    assert_eq!(inbox.empty().await, 0);
}

#[tokio::test(start_paused = true)]
async fn the_inbox_counts_sent_refused_and_its_depth() {
    let (sender, mut inbox) = commands(2);
    sender.send(1_u32).unwrap();
    sender.send(2).unwrap();
    sender.send(3).unwrap_err();
    assert_eq!(
        inbox.counts(),
        Counts {
            sent: 2,
            refused: 1,
            depth: 2
        }
    );

    inbox.next().await.unwrap();
    inbox.empty().await;
    sender.send(4).unwrap();

    // The totals are never reset; the depth follows what is held.
    assert_eq!(
        inbox.counts(),
        Counts {
            sent: 3,
            refused: 1,
            depth: 1
        }
    );
}
