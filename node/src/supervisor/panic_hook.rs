// cspell:word nocapture

//! The panic hook: one function that replaces Rust's own, which would
//! print to standard error. It writes nothing there.
//!
//! Inside a supervised task it only takes a note: where the panic
//! happened and its message, scrubbed and cut. The loop takes the note
//! when it sees the task end, and its one `task panicked` line carries
//! it beside the failure count and the wait. Anywhere else (the loop,
//! `main`, a library's own thread) nobody will follow up, so the hook
//! writes a `fatal` line itself.
//!
//! Two panics abort the whole node, by the language's own rule. A panic
//! inside the hook itself never reaches it: Rust prints its own message
//! to standard error and aborts. A panic while another unwinds (in a
//! `Drop`) does reach the hook, which notes or writes as above, and then
//! the process aborts.

use std::any::Any;
use std::panic::{self, PanicHookInfo};
use std::sync::{Arc, Mutex, PoisonError};

use super::effects::{FatalLine, TaskLog};
use super::task::current_note_slot;
use crate::exit::Exit;

/// The most characters of a panic's message the log keeps, counted
/// after the scrubber has run, so a cut never splits a secret the
/// scrubber would have known.
pub const MESSAGE_LIMIT: usize = 300;

/// Where a panic happened.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct PanicLocation {
    pub file: String,
    pub line: u32,
    pub column: u32,
}

/// What the hook notes of a panic inside a supervised task.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct PanicNote {
    /// `None` only if the language gave the hook no location.
    pub location: Option<PanicLocation>,
    /// The message, scrubbed, then cut to `MESSAGE_LIMIT` characters.
    pub message: String,
}

/// The place one run of a task keeps its panic note. Fresh for every
/// run, so a note from a run that has ended never reaches the next.
#[derive(Clone, Debug, Default)]
pub(super) struct NoteSlot(Arc<Mutex<Option<PanicNote>>>);

impl NoteSlot {
    fn put(&self, note: PanicNote) {
        *self.0.lock().unwrap_or_else(PoisonError::into_inner) = Some(note);
    }

    pub(super) fn take(&self) -> Option<PanicNote> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner).take()
    }
}

/// Replaces the panic hook. `log` takes the `fatal` lines, through the
/// trait the loop writes its own lines with; `scrub` is the log's
/// scrubber, run on every kept message. Neither `scrub` nor the log's
/// `fatal` may panic or take a lock the panicking thread may already
/// hold: either is a panic inside the hook, which aborts the node.
/// Installing it from `main` is the first deployable build's.
pub fn install(log: Box<dyn TaskLog>, scrub: impl Fn(&str) -> String + Send + Sync + 'static) {
    let log = Mutex::new(log);
    panic::set_hook(Box::new(move |info| on_panic(info, &log, &scrub)));
}

fn on_panic(
    info: &PanicHookInfo<'_>,
    log: &Mutex<Box<dyn TaskLog>>,
    scrub: &dyn Fn(&str) -> String,
) {
    let location = info.location().map(|at| PanicLocation {
        file: at.file().to_owned(),
        line: at.line(),
        column: at.column(),
    });
    match current_note_slot() {
        Some(slot) => slot.put(PanicNote {
            location,
            message: kept_message(payload_text(info.payload()), scrub),
        }),
        None => log
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .fatal(&FatalLine {
                location,
                exit_code: Exit::Panic.code(),
            }),
    }
}

/// A panic's message: the text `panic!` was given, or a stand-in for a
/// payload of some other type.
fn payload_text(payload: &(dyn Any + Send)) -> &str {
    match payload.downcast_ref::<&str>() {
        Some(text) => text,
        None => payload
            .downcast_ref::<String>()
            .map_or("Box<dyn Any>", String::as_str),
    }
}

/// `text` scrubbed, rid of any NUL character, which a PostgreSQL `TEXT`
/// refuses, then cut to `MESSAGE_LIMIT` characters. The task-state sender
/// keeps a returned error's text the same way.
pub(crate) fn kept_message(text: &str, scrub: &dyn Fn(&str) -> String) -> String {
    scrub(text)
        .chars()
        .filter(|c| *c != '\0')
        .take(MESSAGE_LIMIT)
        .collect()
}

#[cfg(test)]
pub(crate) mod child {
    //! A test that installs the hook runs in a child process: the hook is
    //! the whole process's, and in the parent it would swallow every other
    //! test's panic message. The child is this test binary again, running
    //! one ignored test, and the parent checks it passed with nothing at
    //! all on standard error.

    use std::env;
    use std::process::Command;

    const ENV: &str = "DROPSET_NODE_PANIC_HOOK_CHILD";

    /// Whether this process is a child run. A child test returns at once
    /// otherwise, so `--ignored` never installs the hook in a parent.
    pub fn is_child() -> bool {
        // Through the settings' one door to the environment.
        crate::settings::env::snapshot()
            .iter()
            .any(|(name, _)| name == ENV)
    }

    /// The test name the test harness uses for `name` in the module at `module`
    /// (`module_path!()`), which drops the crate's own name.
    pub fn name(module: &str, name: &str) -> String {
        let path = module.split_once("::").map_or("", |(_, rest)| rest);
        format!("{path}::{name}")
    }

    /// Runs the ignored test `name` alone in a fresh copy of this binary.
    pub fn run(name: &str) {
        let output = Command::new(env::current_exe().unwrap())
            .args([name, "--exact", "--ignored", "--nocapture"])
            .args(["--test-threads", "1"])
            .env(ENV, "1")
            .output()
            .unwrap();
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(output.status.success(), "{name}:\n{stdout}\n{stderr}");
        assert!(stdout.contains("1 passed"), "{name} did not run:\n{stdout}");
        assert_eq!(stderr, "", "{name} wrote to standard error");
    }
}

#[cfg(test)]
mod tests {
    use std::thread;

    use super::*;
    use crate::supervisor::effects::fake::{Journal, Seen};

    #[test]
    fn a_long_message_is_scrubbed_then_cut() {
        let seen = Mutex::new(vec![]);
        let scrub = |text: &str| {
            seen.lock().unwrap().push(text.chars().count());
            text.replace("secret", "[gone]")
        };
        // A secret across the cut: cut first, and the scrubber would see
        // only its first half and keep it.
        let text = format!("{}secret{}", "x".repeat(MESSAGE_LIMIT - 2), "y".repeat(50));
        let kept = kept_message(&text, &scrub);
        assert_eq!(*seen.lock().unwrap(), [MESSAGE_LIMIT + 54]);
        assert_eq!(kept.chars().count(), MESSAGE_LIMIT);
        assert_eq!(kept, format!("{}[g", "x".repeat(MESSAGE_LIMIT - 2)));
    }

    #[test]
    fn a_nul_is_stripped_before_the_cut() {
        let text = format!("a\0b{}", "\0".repeat(MESSAGE_LIMIT));
        assert_eq!(kept_message(&text, &str::to_owned), "ab");
        // The scrubber's own output is stripped too.
        assert_eq!(kept_message("x", &|_: &str| "\0y\0".to_owned()), "y");
    }

    #[test]
    fn the_cut_counts_characters_not_bytes() {
        let kept = kept_message(&"é".repeat(MESSAGE_LIMIT + 1), &str::to_owned);
        assert_eq!(kept, "é".repeat(MESSAGE_LIMIT));
    }

    #[test]
    fn a_payload_of_any_type_has_a_message() {
        let text: Box<dyn Any + Send> = Box::new("static");
        assert_eq!(payload_text(text.as_ref()), "static");
        let owned: Box<dyn Any + Send> = Box::new(String::from("formatted"));
        assert_eq!(payload_text(owned.as_ref()), "formatted");
        let other: Box<dyn Any + Send> = Box::new(7_u8);
        assert_eq!(payload_text(other.as_ref()), "Box<dyn Any>");
    }

    #[test]
    fn a_panic_outside_any_task_is_one_fatal_line() {
        child::run(&child::name(module_path!(), "fatal_line_child"));
    }

    #[test]
    #[ignore = "run in its own process by the test above"]
    fn fatal_line_child() {
        if !child::is_child() {
            return;
        }
        let journal = Journal::new();
        install(Box::new(journal.clone()), str::to_owned);
        let line = line!() + 1;
        let joined = thread::spawn(|| panic!("not in a task")).join();
        // Rust's own hook again, so a failed assertion below says why.
        drop(panic::take_hook());

        assert!(joined.is_err());
        let seen: Vec<Seen> = journal.all().into_iter().map(|(_, s)| s).collect();
        let [Seen::Fatal(fatal)] = seen.as_slice() else {
            panic!("not one fatal line: {seen:?}");
        };
        assert_eq!(fatal.exit_code, 101);
        let location = fatal.location.as_ref().unwrap();
        assert_eq!((location.file.as_str(), location.line), (file!(), line));
    }
}
