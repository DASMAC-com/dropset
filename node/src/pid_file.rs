//! The pid file: `dropset-node.pid` in the run directory, holding the
//! node's process id in decimal and a newline, so a command can send the
//! running node a signal without assuming it is process 1. Only the running
//! node writes or removes it. See `docs/node.md`, "The pid file".

use std::fs;
use std::io::{self, ErrorKind};
use std::path::{Path, PathBuf};

/// The file's name inside the run directory.
pub const FILE_NAME: &str = "dropset-node.pid";

/// A pid file this node wrote. Dropping it leaves the file in place, which
/// is what a fatal exit, a panic or a kill does too; only a clean stop
/// calls [`PidFile::remove`].
#[derive(Debug)]
pub struct PidFile {
    path: PathBuf,
    contents: String,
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
    /// half a number.
    pub fn write(dir: &Path, id: u32) -> Result<PidFile, WriteError> {
        let path = dir.join(FILE_NAME);
        let contents = contents(id);
        // Named for the process, so two nodes starting together in one
        // directory never write the same temporary file.
        let temp = dir.join(format!("{FILE_NAME}.{id}.tmp"));
        let written = fs::write(&temp, &contents).and_then(|()| fs::rename(&temp, &path));
        match written {
            Ok(()) => Ok(PidFile { path, contents }),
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
    fn a_directory_that_is_not_there_fails_naming_the_file() {
        let parent = dir("missing");
        let dir = parent.join("absent");
        let err = PidFile::write(&dir, 1).expect_err("no directory");
        assert_eq!(err.path, dir.join(FILE_NAME));
        assert_eq!(err.error.kind(), ErrorKind::NotFound);
        fs::remove_dir_all(&parent).expect("clean up");
    }
}
