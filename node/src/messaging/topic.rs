//! A topic: one latest value, one owner that may publish it, any task may
//! read it, and a reader that falls behind skips to the newest and never
//! gets a backlog. Every topic is read through this one generic
//! [`Reader`].
//!
//! A topic's value is cheap to copy: a few words, or a pointer to shared
//! data. Every read hands back a copy, so no reader holds the value while
//! the owner publishes.

use std::fmt;
use std::sync::Arc;

use tokio::sync::watch;

/// A new topic, holding `first` until the owner publishes: a topic always
/// has a value.
pub fn topic<T: Clone>(first: T) -> Publisher<T> {
    Publisher(Arc::new(watch::Sender::new(first)))
}

/// The writing end of a topic, held by its one owner. The runtime keeps
/// it and lends a clone to each run of the owning task, so its readers
/// outlive the owner's restarts. Every clone publishes the same topic;
/// the topic is gone for good once the last clone is dropped. `T` is
/// cheap to copy: a few words, or a pointer to shared data.
pub struct Publisher<T>(Arc<watch::Sender<T>>);

impl<T> Clone for Publisher<T> {
    fn clone(&self) -> Self {
        Self(Arc::clone(&self.0))
    }
}

impl<T: Clone> Publisher<T> {
    /// Sets the value. Never waits, and succeeds whether or not anyone
    /// reads.
    pub fn publish(&self, value: T) {
        self.0.send_replace(value);
    }

    /// A new reader of the topic, which has seen the value now.
    pub fn reader(&self) -> Reader<T> {
        Reader(self.0.subscribe())
    }

    /// A copy of the value now, for the owner: what it last published.
    pub fn value(&self) -> T {
        self.0.borrow().clone()
    }
}

impl<T: fmt::Debug> fmt::Debug for Publisher<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_tuple("Publisher").field(&*self.0.borrow()).finish()
    }
}

/// How a task reads a topic. Cheap to clone; each clone tracks on its
/// own which value it saw last. A new reader calls [`Reader::latest`]
/// first. `T` is cheap to copy: a few words, or a pointer to shared
/// data.
///
/// The value is only ever copied out: the channel underneath is never
/// handed out and its borrow never leaves this type, so no reader can
/// make the owner wait.
#[derive(Clone)]
pub struct Reader<T>(watch::Receiver<T>);

impl<T: Clone> Reader<T> {
    /// A copy of the value now, marked seen.
    pub fn latest(&mut self) -> T {
        self.0.borrow_and_update().clone()
    }

    /// A copy of the value now, not marked seen: for a lookup that holds
    /// the reader behind a shared reference and never waits on it.
    pub fn value(&self) -> T {
        self.0.borrow().clone()
    }

    /// Waits until the value is newer than the last one this reader saw
    /// and returns a copy of it, marked seen. A reader busy through five
    /// publishes wakes once and gets the fifth. `Closed` once the topic is
    /// gone for good.
    pub async fn changed(&mut self) -> Result<T, Closed> {
        self.0.changed().await.map_err(|_| Closed)?;
        Ok(self.latest())
    }

    /// Whether the topic is gone for good. Its last value stays
    /// readable through `latest`.
    pub fn is_closed(&self) -> bool {
        self.0.has_changed().is_err()
    }
}

impl<T: fmt::Debug> fmt::Debug for Reader<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_tuple("Reader").field(&*self.0.borrow()).finish()
    }
}

/// A topic gone for good: every clone of its publisher is dropped.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Closed;

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use tokio::time::timeout;

    use super::*;

    const WAIT: Duration = Duration::from_secs(60);

    #[test]
    fn a_topic_has_its_first_value_before_any_publish() {
        let publisher = topic(7_u64);
        assert_eq!(publisher.reader().latest(), 7);
    }

    #[test]
    fn publish_succeeds_with_no_reader_at_all() {
        let publisher = topic(0_u64);
        publisher.publish(1);
        publisher.publish(2);
        assert_eq!(publisher.reader().latest(), 2);
    }

    #[tokio::test(start_paused = true)]
    async fn a_reader_that_never_reads_holds_up_no_publish() {
        let publisher = topic(0_u64);
        let idle = publisher.reader();
        for value in 1..=1_000 {
            publisher.publish(value);
        }
        drop(idle);
        assert_eq!(publisher.reader().latest(), 1_000);
    }

    #[tokio::test(start_paused = true)]
    async fn latest_marks_the_value_seen() {
        let publisher = topic(0_u64);
        let mut reader = publisher.reader();
        publisher.publish(1);
        assert_eq!(reader.latest(), 1);
        let waited = timeout(WAIT, reader.changed()).await;
        assert!(waited.is_err(), "a seen value must not wake the reader");
    }

    #[tokio::test(start_paused = true)]
    async fn changed_waits_for_a_publish() {
        let publisher = topic(0_u64);
        let mut reader = publisher.reader();
        let waiting = tokio::spawn(async move { reader.changed().await });
        tokio::task::yield_now().await;
        assert!(!waiting.is_finished());
        publisher.publish(1);
        assert_eq!(waiting.await.unwrap(), Ok(1));
    }

    #[tokio::test(start_paused = true)]
    async fn a_reader_busy_through_five_publishes_wakes_once_with_the_fifth() {
        let publisher = topic(0_u64);
        let mut reader = publisher.reader();
        for value in 1..=5 {
            publisher.publish(value);
        }
        assert_eq!(reader.changed().await, Ok(5));
        let again = timeout(WAIT, reader.changed()).await;
        assert!(again.is_err(), "the four skipped values are no backlog");
    }

    #[tokio::test(start_paused = true)]
    async fn changed_is_closed_once_every_publisher_is_dropped() {
        let publisher = topic(0_u64);
        let mut reader = publisher.reader();
        drop(publisher);
        assert_eq!(reader.changed().await, Err(Closed));
        // The last value stays readable.
        assert_eq!(reader.latest(), 0);
    }

    #[tokio::test(start_paused = true)]
    async fn a_value_published_before_the_close_is_still_delivered() {
        let publisher = topic(0_u64);
        let mut reader = publisher.reader();
        publisher.publish(1);
        drop(publisher);
        assert_eq!(reader.changed().await, Ok(1));
        assert_eq!(reader.changed().await, Err(Closed));
    }

    #[tokio::test(start_paused = true)]
    async fn a_reader_outlives_a_run_the_publisher_was_lent_to() {
        let owned = topic(0_u64);
        let mut reader = owned.reader();
        let lent = owned.clone();
        lent.publish(1);
        drop(lent);
        assert_eq!(reader.changed().await, Ok(1));
        owned.clone().publish(2);
        assert_eq!(reader.changed().await, Ok(2));
    }

    #[tokio::test(start_paused = true)]
    async fn each_clone_of_a_reader_sees_changes_on_its_own() {
        let publisher = topic(0_u64);
        let mut first = publisher.reader();
        let mut second = first.clone();
        publisher.publish(1);
        assert_eq!(first.changed().await, Ok(1));
        assert_eq!(second.changed().await, Ok(1));
    }
}
