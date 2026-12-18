// cspell:word Errno
// cspell:word geteuid
// cspell:word NONBLOCK
// cspell:word SRCH

//! The pid file: `dropset-node.pid` in the run directory, holding the
//! node's process id in decimal and a newline, so a command can send the
//! running node a signal without assuming it is process 1. Only the running
//! node writes or removes it, and it holds an exclusive lock on the file for
//! its life, so a file nobody holds the lock on names no live node. See
//! `docs/node/running.md`, "The pid file".

use std::fs::{self, File, OpenOptions, TryLockError};
use std::io::{self, ErrorKind, Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

use rustix::fs::OFlags;
use rustix::process::{geteuid, kill_process, Pid, Signal};

/// The file's name inside the run directory.
pub const FILE_NAME: &str = "dropset-node.pid";

/// A pid file this node wrote, its lock held while this lives. Dropping it
/// leaves the file in place, which is what a fatal exit, a panic or a kill
/// does too, and the system drops the lock however the process ends; only
/// a clean stop calls [`PidFile::remove`].
#[derive(Debug)]
pub struct PidFile {
    path: PathBuf,
    contents: String,
    /// The open file the lock is on, kept open for the node's life.
    _locked: File,
}

/// What [`signal_node`] did.
#[derive(Debug, PartialEq, Eq)]
pub enum Signalled {
    /// The file's process held the lock and was sent the reload signal.
    Sent { pid: u32 },
    /// No node is running: no file, a link or anything but a regular file,
    /// a file that is not a process id, a file nobody holds the lock on,
    /// or a process gone by the signal.
    NoNode,
    /// Nothing was sent: the file could not be opened (no pid, then), the
    /// held file's owner may not steer the signal, the lock could not be
    /// tried, or the signal was refused. With the reason, the system's
    /// text where it has one.
    Refused { pid: Option<u32>, error: String },
}

/// A write that failed, with the path it was for.
#[derive(Debug)]
pub struct WriteError {
    pub path: PathBuf,
    pub error: io::Error,
}

/// What a clean stop found.
#[derive(Debug, PartialEq, Eq)]
pub enum Removal {
    /// The file held this node's id and is gone.
    Removed,
    /// The file holds another id, so another node now owns it, or someone
    /// removed it already. Either way it is left alone.
    NotOurs,
}

/// The file's whole text for a process id.
fn contents(id: u32) -> String {
    format!("{id}\n")
}

impl PidFile {
    /// Writes `id` to the pid file in `dir`, overwriting whatever is there
    /// without asking whether its process is alive. The text goes to a
    /// temporary file beside it first, renamed over, so a reader never sees
    /// half a number. The lock is taken on the temporary file before its
    /// text and goes with it through the rename, so the file is never
    /// there unlocked while this node lives. The temporary file is made
    /// new, after removing whatever has its name, so a link planted there
    /// is never written through.
    pub fn write(dir: &Path, id: u32) -> Result<PidFile, WriteError> {
        let path = dir.join(FILE_NAME);
        let contents = contents(id);
        // Named for the process, so two nodes starting together in one
        // directory never write the same temporary file.
        let temp = dir.join(format!("{FILE_NAME}.{id}.tmp"));
        let created = match fs::remove_file(&temp) {
            Err(error) if error.kind() != ErrorKind::NotFound => Err(error),
            // Only the node's user may open it, so no other user can take
            // its lock on a stale file and pass for a live node.
            _ => OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .open(&temp),
        };
        let written = created.and_then(|mut file| {
            file.try_lock().map_err(|error| match error {
                TryLockError::Error(error) => error,
                TryLockError::WouldBlock => io::Error::from(ErrorKind::WouldBlock),
            })?;
            file.write_all(contents.as_bytes())?;
            fs::rename(&temp, &path)?;
            Ok(file)
        });
        match written {
            Ok(file) => Ok(PidFile {
                path,
                contents,
                _locked: file,
            }),
            Err(error) => {
                // Best effort: the write already failed, and a stray
                // temporary file is all this could leave.
                let _ = fs::remove_file(&temp);
                Err(WriteError { path, error })
            }
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// Removes the file if it still holds this node's id. A second node
    /// started in the same directory will have overwritten it, and this one
    /// must not delete that node's file on its way out. The check and the
    /// unlink are two calls, with no compare-and-unlink on POSIX, so a write
    /// landing between them is lost; that needs a start and a stop in the
    /// same instant, and costs a missing file, never a wrong one.
    pub fn remove(self) -> io::Result<Removal> {
        match fs::read_to_string(&self.path) {
            Ok(text) if text == self.contents => {}
            Ok(_) => return Ok(Removal::NotOurs),
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(Removal::NotOurs),
            Err(error) => return Err(error),
        }
        match fs::remove_file(&self.path) {
            Ok(()) => Ok(Removal::Removed),
            Err(error) if error.kind() == ErrorKind::NotFound => Ok(Removal::NotOurs),
            Err(error) => Err(error),
        }
    }
}

/// The most a pid file is read: a valid one is at most 11 bytes.
const READ_MAX: u64 = 32;

/// Why a held pid file is not signalled when its owner does not match.
const NOT_OURS: &str = "the pid file's owner is neither this user nor the process's";

/// Whether a held pid file owned by `file_owner` may steer a signal. A
/// caller other than root signals only through a file of its own. Root,
/// which an exec into the node's container may run as, signals only a
/// process owned by the file's owner, read from `/proc` (`process_owner`,
/// none where there is no `/proc`), or a file root owns: so a file another
/// user planted can at most reach that user's own processes.
fn may_signal(file_owner: u32, caller: u32, process_owner: Option<u32>) -> bool {
    match caller {
        0 => file_owner == 0 || process_owner == Some(file_owner),
        _ => file_owner == caller,
    }
}

/// Sends the reload signal, SIGHUP, to the node whose pid file is in
/// `run_dir`, but only if that node is alive: it reads the file, tries the
/// node's lock, shared, and signals only when someone holds it exclusively.
/// A stale file, whose process id may since be a stranger's, is not
/// signalled; nor is a link or anything but a regular file. A held file
/// whose owner fails [`may_signal`] is refused, since in a shared
/// directory such as `/tmp` another user could plant and lock one. A
/// process that exits and whose id is reused in the instant between the
/// check and the signal is the one gap left. Waits for nothing.
pub fn signal_node(run_dir: &Path) -> Signalled {
    // No link is followed, and a FIFO's open does not wait for a writer.
    let flags = (OFlags::NOFOLLOW | OFlags::NONBLOCK).bits().cast_signed();
    let opened = OpenOptions::new()
        .read(true)
        .custom_flags(flags)
        .open(run_dir.join(FILE_NAME));
    let file = match opened {
        Ok(file) => file,
        // No file, or a link refused: no node. Any other failure, such as
        // a file this user may not read, says nothing about the node.
        Err(error)
            if error.kind() == ErrorKind::NotFound
                || error.raw_os_error() == Some(rustix::io::Errno::LOOP.raw_os_error()) =>
        {
            return Signalled::NoNode
        }
        Err(error) => {
            return Signalled::Refused {
                pid: None,
                error: error.to_string(),
            }
        }
    };
    let Ok(meta) = file.metadata() else {
        return Signalled::NoNode;
    };
    if !meta.is_file() {
        return Signalled::NoNode;
    }
    let mut text = String::new();
    if (&file).take(READ_MAX).read_to_string(&mut text).is_err() {
        return Signalled::NoNode;
    }
    let Some((id, pid)) = process_id(&text) else {
        return Signalled::NoNode;
    };
    // Shared, so two probes at once never take each other for the node.
    match file.try_lock_shared() {
        // Taken, so nobody held it: dropping the file lets it go.
        Ok(()) => return Signalled::NoNode,
        Err(TryLockError::WouldBlock) => {}
        Err(TryLockError::Error(error)) => {
            return Signalled::Refused {
                pid: Some(id),
                error: error.to_string(),
            }
        }
    }
    let process_owner = fs::metadata(format!("/proc/{id}")).ok().map(|m| m.uid());
    if !may_signal(meta.uid(), geteuid().as_raw(), process_owner) {
        return Signalled::Refused {
            pid: Some(id),
            error: NOT_OURS.to_owned(),
        };
    }
    match kill_process(pid, Signal::HUP) {
        Ok(()) => Signalled::Sent { pid: id },
        Err(rustix::io::Errno::SRCH) => Signalled::NoNode,
        Err(error) => Signalled::Refused {
            pid: Some(id),
            error: io::Error::from(error).to_string(),
        },
    }
}

/// The file's process id, if its text is exactly what [`PidFile::write`]
/// writes for one: decimal digits and a newline, naming a process other
/// than 0.
fn process_id(text: &str) -> Option<(u32, Pid)> {
    let digits = text.strip_suffix('\n')?;
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let id: u32 = digits.parse().ok()?;
    let pid = Pid::from_raw(i32::try_from(id).ok()?)?;
    Some((id, pid))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A fresh directory of this test's own, so tests run side by side
    /// never share a file.
    fn dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "dropset-node-pid-unit-{}-{name}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("create the test directory");
        dir
    }

    fn entries(dir: &Path) -> Vec<String> {
        let mut names: Vec<String> = fs::read_dir(dir)
            .expect("read the test directory")
            .map(|e| {
                e.expect("an entry")
                    .file_name()
                    .to_string_lossy()
                    .into_owned()
            })
            .collect();
        names.sort();
        names
    }

    #[test]
    fn the_file_holds_the_id_and_a_newline_and_nothing_else() {
        let dir = dir("contents");
        let file = PidFile::write(&dir, 4242).expect("write");
        assert_eq!(file.path(), dir.join(FILE_NAME));
        assert_eq!(fs::read_to_string(file.path()).expect("read"), "4242\n");
        assert_eq!(entries(&dir), [FILE_NAME], "no temporary file is left");
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn a_file_already_there_is_overwritten() {
        let dir = dir("overwrite");
        fs::write(dir.join(FILE_NAME), "not a number at all").expect("seed");
        PidFile::write(&dir, 7).expect("write");
        assert_eq!(
            fs::read_to_string(dir.join(FILE_NAME)).expect("read"),
            "7\n"
        );
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn removal_takes_only_this_nodes_file() {
        let dir = dir("remove");
        let file = PidFile::write(&dir, 11).expect("write");
        assert_eq!(file.remove().expect("remove"), Removal::Removed);
        assert!(entries(&dir).is_empty());

        let file = PidFile::write(&dir, 11).expect("write");
        fs::write(dir.join(FILE_NAME), "12\n").expect("a second node");
        assert_eq!(file.remove().expect("remove"), Removal::NotOurs);
        assert_eq!(
            fs::read_to_string(dir.join(FILE_NAME)).expect("read"),
            "12\n"
        );

        let file = PidFile::write(&dir, 11).expect("write");
        fs::remove_file(dir.join(FILE_NAME)).expect("removed by hand");
        assert_eq!(file.remove().expect("remove"), Removal::NotOurs);
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn the_written_file_is_locked_while_the_node_holds_it() {
        let dir = dir("locked");
        let file = PidFile::write(&dir, 4242).expect("write");
        let probe = File::open(dir.join(FILE_NAME)).expect("open");
        assert!(matches!(probe.try_lock(), Err(TryLockError::WouldBlock)));
        drop(file);
        assert!(probe.try_lock().is_ok(), "dropped with the node");
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn no_file_or_one_not_naming_a_process_is_no_node() {
        let dir = dir("no-node");
        assert_eq!(signal_node(&dir), Signalled::NoNode, "no file");
        for text in ["", "\n", "hello\n", "12", "+12\n", "0\n", "4294967295\n"] {
            fs::write(dir.join(FILE_NAME), text).expect("seed");
            assert_eq!(signal_node(&dir), Signalled::NoNode, "{text:?}");
        }
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn a_file_nobody_holds_is_never_signalled() {
        // This process's own id, unlocked: a signal would end the test.
        let dir = dir("stale");
        fs::write(dir.join(FILE_NAME), contents(std::process::id())).expect("seed");
        assert_eq!(signal_node(&dir), Signalled::NoNode);
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn another_probe_holding_the_file_is_not_a_node() {
        // A second reload's probe holds it shared: still no node, so this
        // process's own id is never signalled.
        let dir = dir("probe");
        fs::write(dir.join(FILE_NAME), contents(std::process::id())).expect("seed");
        let other = File::open(dir.join(FILE_NAME)).expect("open");
        other.try_lock_shared().expect("the other probe's lock");
        assert_eq!(signal_node(&dir), Signalled::NoNode);
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn a_link_in_place_of_the_file_is_never_followed() {
        // The link names a live, locked file holding this process's id.
        let dir = dir("link");
        let elsewhere = dir.join("elsewhere");
        fs::create_dir_all(&elsewhere).expect("create");
        let _held = PidFile::write(&elsewhere, std::process::id()).expect("write");
        std::os::unix::fs::symlink(elsewhere.join(FILE_NAME), dir.join(FILE_NAME)).expect("link");
        assert_eq!(signal_node(&dir), Signalled::NoNode);
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn a_link_at_the_temporary_name_is_never_written_through() {
        let dir = dir("temp-link");
        let target = dir.join("target");
        fs::write(&target, "keep me").expect("seed");
        let temp = dir.join(format!("{FILE_NAME}.9.tmp"));
        std::os::unix::fs::symlink(&target, &temp).expect("link");
        PidFile::write(&dir, 9).expect("write");
        assert_eq!(fs::read_to_string(&target).expect("read"), "keep me");
        assert_eq!(
            fs::read_to_string(dir.join(FILE_NAME)).expect("read"),
            "9\n"
        );
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn only_the_node_user_may_open_the_file() {
        use std::os::unix::fs::PermissionsExt;
        let dir = dir("mode");
        let file = PidFile::write(&dir, 5).expect("write");
        let mode = fs::metadata(file.path())
            .expect("stat")
            .permissions()
            .mode();
        assert_eq!(mode & 0o777, 0o600);
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn a_files_owner_steers_a_signal_only_to_its_own() {
        // Not root: the file must be the caller's.
        assert!(may_signal(501, 501, None));
        assert!(!may_signal(502, 501, Some(502)));
        // Root, as an exec into the container may be: the process must be the
        // file owner's, or the file root's.
        assert!(may_signal(10001, 0, Some(10001)));
        assert!(!may_signal(10001, 0, Some(0)), "a planted file naming init");
        assert!(!may_signal(10001, 0, None), "no /proc to read");
        assert!(may_signal(0, 0, None));
    }

    #[test]
    fn a_held_file_whose_process_is_gone_is_no_node() {
        // Above any real process id, yet locked: the signal finds nobody.
        let dir = dir("gone");
        let _file = PidFile::write(&dir, 0x7fff_fff0).expect("write");
        assert_eq!(signal_node(&dir), Signalled::NoNode);
        fs::remove_dir_all(&dir).expect("clean up");
    }

    #[test]
    fn the_process_id_is_digits_and_a_newline() {
        assert_eq!(process_id("42\n").map(|(id, _)| id), Some(42));
        for bad in ["42", "42\n\n", " 42\n", "-1\n", "0\n", "2147483648\n"] {
            assert!(process_id(bad).is_none(), "{bad:?}");
        }
    }

    #[test]
    fn a_directory_that_is_not_there_fails_naming_the_file() {
        let parent = dir("missing");
        let dir = parent.join("absent");
        let err = PidFile::write(&dir, 1).expect_err("no directory");
        assert_eq!(err.path, dir.join(FILE_NAME));
        assert_eq!(err.error.kind(), ErrorKind::NotFound);
        fs::remove_dir_all(&parent).expect("clean up");
    }
}
