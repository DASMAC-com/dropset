//! The node's log: one JSON object per line on standard output, `ts`,
//! `level` and `msg` first, then the line's own fields in a fixed order.
//! Every line the node writes is an entry in [`Line`]'s one list; see
//! `docs/node/running.md`, "What it prints".
//!
//! A line is written whole, in one write under one lock, so two never mix.
//! A failed write loses that one line and the node runs on: the logger
//! never logs, never retries and never panics outward.
//!
//! A line asked for on a thread already inside a write is dropped. The
//! one caller that can do that is the panic hook, for a panic inside the
//! logger itself: waiting would deadlock on the lock the panicking write
//! holds, and its `fatal` line would be false, since the logger catches
//! the panic and the node runs on.

mod chain;
mod line;
mod time;

use std::cell::Cell;
use std::io::{self, Write};
use std::panic::{self, AssertUnwindSafe};
use std::sync::{Mutex, PoisonError};
use std::time::SystemTime;

pub use chain::{Asked, ChainBeat, ChainLine};
#[cfg(test)]
pub use line::Msg;
pub use line::{Beat, Behind, FatalError, Line, Origin, StopSignal, VenueBeat};

thread_local! {
    /// Whether this thread is inside `Logger::log`, on any logger.
    static WRITING: Cell<bool> = const { Cell::new(false) };
}

/// How a line is graded: something expected happened, something is worse
/// than it should be and the node is coping, or something is lost or
/// broken until a retry succeeds or a person acts.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Level {
    Info,
    Warn,
    Error,
}

impl Level {
    pub fn as_str(self) -> &'static str {
        match self {
            Level::Info => "info",
            Level::Warn => "warn",
            Level::Error => "error",
        }
    }
}

/// One field's value. There are no floating-point numbers, and no `null`:
/// a field with nothing to say is left out of the line.
#[derive(Clone, Debug)]
pub enum Value {
    /// Free text, cut to [`TEXT_LIMIT`] characters when written.
    Text(String),
    Number(u64),
    /// A whole number that may be below zero.
    Signed(i64),
    Bool(bool),
    /// Cut to [`LIST_LIMIT`] entries when written.
    List(Vec<String>),
    /// One flat object of whole numbers, every one always written.
    Counts(Vec<(&'static str, u64)>),
}

/// The most characters a free-text value keeps; a cut one ends in `…`.
pub const TEXT_LIMIT: usize = 1_000;

/// The most entries a list keeps; a cut one's last entry is `…`.
pub const LIST_LIMIT: usize = 50;

const ELLIPSIS: &str = "…";

/// Cuts `text` to `limit` characters, the last of them `…`, when longer.
fn cut_text(text: &str, limit: usize) -> String {
    if text.chars().count() <= limit {
        return text.to_owned();
    }
    let mut cut: String = text.chars().take(limit.saturating_sub(1)).collect();
    cut.push_str(ELLIPSIS);
    cut
}

/// Cuts `list` to `limit` entries, the last of them `…`, when longer.
fn cut_list(list: &[String], limit: usize) -> Vec<String> {
    if list.len() <= limit {
        return list.to_vec();
    }
    let mut cut: Vec<String> = list[..limit.saturating_sub(1)].to_vec();
    cut.push(ELLIPSIS.to_owned());
    cut
}

fn json_string(text: &str) -> String {
    // Serializing a string cannot fail; an empty string is the fallback the
    // logger takes rather than a panic.
    serde_json::to_string(text).unwrap_or_default()
}

fn json_value(value: &Value) -> String {
    match value {
        Value::Text(text) => json_string(&cut_text(text, TEXT_LIMIT)),
        Value::Number(n) => n.to_string(),
        Value::Signed(n) => n.to_string(),
        Value::Bool(b) => b.to_string(),
        Value::List(list) => serde_json::to_string(&cut_list(list, LIST_LIMIT)).unwrap_or_default(),
        Value::Counts(counts) => {
            let fields: Vec<String> = counts
                .iter()
                .map(|(name, n)| format!("{}:{n}", json_string(name)))
                .collect();
            format!("{{{}}}", fields.join(","))
        }
    }
}

/// The whole line for `line` at `at`, newline included.
pub fn render(line: &Line, at: SystemTime) -> String {
    let mut out = String::with_capacity(128);
    out.push_str("{\"ts\":");
    out.push_str(&json_string(&time::rfc3339_micros(at)));
    out.push_str(",\"level\":");
    out.push_str(&json_string(line.level().as_str()));
    out.push_str(",\"msg\":");
    out.push_str(&json_string(line.msg().as_str()));
    for (name, value) in line.fields() {
        out.push(',');
        out.push_str(&json_string(name));
        out.push(':');
        out.push_str(&json_value(&value));
    }
    out.push_str("}\n");
    out
}

/// Where the time a line is stamped with comes from: the system clock in
/// the node, a fixed one in a test.
type Clock = Box<dyn Fn() -> SystemTime + Send + Sync>;

/// The sink, and whether the last write to it may have stopped partway.
struct Sink {
    out: Box<dyn Write + Send>,
    torn: bool,
}

/// Writes lines to one sink, whole and in turn.
pub struct Logger {
    clock: Clock,
    sink: Mutex<Sink>,
}

impl Logger {
    /// The node's logger: standard output, the system clock.
    pub fn stdout() -> Logger {
        Logger::new(Box::new(SystemTime::now), Box::new(io::stdout()))
    }

    pub fn new(clock: Clock, out: Box<dyn Write + Send>) -> Logger {
        Logger {
            clock,
            sink: Mutex::new(Sink { out, torn: false }),
        }
    }

    /// Writes `line`, stamped with the time of the call, in one write. A
    /// failure anywhere in here loses this one line and nothing else. A
    /// call from inside a write on this thread writes nothing.
    pub fn log(&self, line: &Line) {
        if WRITING.replace(true) {
            return;
        }
        self.write(line);
        WRITING.set(false);
    }

    fn write(&self, line: &Line) {
        let _ = panic::catch_unwind(AssertUnwindSafe(|| {
            let mut text = render(line, (self.clock)());
            // A panic while the lock was held does not leave it shut: the
            // sink is still a sink, and the next line is written whole.
            let mut sink = self.sink.lock().unwrap_or_else(PoisonError::into_inner);
            // A write that stopped partway left a fragment with no newline;
            // ending it first keeps this line from joining onto it.
            if sink.torn {
                text.insert(0, '\n');
            }
            // Torn until the write is known to have ended: a panic in the
            // sink leaves it so, since how much went out is unknown.
            sink.torn = true;
            // The reader having gone is not the node's failure: ignored.
            let written = write_counted(&mut sink.out, text.as_bytes());
            sink.torn = written > 0 && written < text.len();
            let _ = sink.out.flush();
        }));
    }
}

/// Writes all of `bytes`, as `write_all` does, but returns how many went
/// out before any failure, so a write that failed at once is not mistaken
/// for one that stopped partway.
fn write_counted(out: &mut dyn Write, bytes: &[u8]) -> usize {
    let mut written = 0;
    while written < bytes.len() {
        match out.write(&bytes[written..]) {
            Ok(0) => break,
            Ok(n) => written += n,
            Err(err) if err.kind() == io::ErrorKind::Interrupted => {}
            Err(_) => break,
        }
    }
    written
}

#[cfg(test)]
mod tests;
