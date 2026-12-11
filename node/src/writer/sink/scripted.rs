//! A sink for tests only: it answers each call from a script and records
//! every batch it was handed. It is compiled only under `cfg(test)`, so the
//! shipped node never holds it.

use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use super::{Sink, SinkError};
use crate::records::Stamped;

/// One scripted answer to one `write`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Answer {
    Accept,
    Unavailable,
    Rejected,
    /// Wait this long, then give the inner answer. A cancel lands here.
    After(Duration, Box<Answer>),
}

impl Answer {
    /// Wait `wait`, then give `answer`.
    pub fn after(wait: Duration, answer: Answer) -> Self {
        Answer::After(wait, Box::new(answer))
    }
}

/// Plays its script one answer per call, in order. A call past the end of
/// the script panics: the test did not script it.
#[derive(Debug)]
pub struct ScriptedSink {
    script: VecDeque<Answer>,
    seen: Seen,
}

impl ScriptedSink {
    pub fn new(script: impl IntoIterator<Item = Answer>) -> Self {
        Self {
            script: script.into_iter().collect(),
            seen: Seen::default(),
        }
    }

    /// A handle to the batches handed in, taken before the sink is given
    /// away.
    pub fn seen(&self) -> Seen {
        self.seen.clone()
    }
}

impl Sink for ScriptedSink {
    async fn write(&mut self, batch: &[Stamped]) -> Result<(), SinkError> {
        // Recorded on entry, so a call cancelled while it waits is seen too.
        self.seen.push(batch.to_vec());
        let mut answer = self
            .script
            .pop_front()
            .expect("the script has an answer for every call");
        loop {
            match answer {
                Answer::Accept => return Ok(()),
                Answer::Unavailable => {
                    return Err(SinkError::Unavailable("scripted unavailable".to_owned()));
                }
                Answer::Rejected => {
                    return Err(SinkError::Rejected("scripted rejection".to_owned()));
                }
                Answer::After(wait, then) => {
                    tokio::time::sleep(wait).await;
                    answer = *then;
                }
            }
        }
    }
}

/// Every batch a `ScriptedSink` was handed, one entry per call, in order.
#[derive(Clone, Debug, Default)]
pub struct Seen {
    batches: Arc<Mutex<Vec<Vec<Stamped>>>>,
}

impl Seen {
    fn push(&self, batch: Vec<Stamped>) {
        self.batches
            .lock()
            .expect("no test panics holding the lock")
            .push(batch);
    }

    /// The batches so far, copied out.
    pub fn batches(&self) -> Vec<Vec<Stamped>> {
        self.batches
            .lock()
            .expect("no test panics holding the lock")
            .clone()
    }
}
