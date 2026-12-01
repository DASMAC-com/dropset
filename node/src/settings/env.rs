//! The one door to the process environment. The node takes a single
//! snapshot here, at the top of `main`, and every other part of the crate
//! works on that snapshot; a test below fails if any other file under
//! `node/src` reads the environment itself.

use std::ffi::OsString;

/// Every variable in the process environment, names and values as the
/// operating system holds them, so a value that is not UTF-8 reaches the
/// loader as an error rather than a panic.
pub fn snapshot() -> Vec<(OsString, OsString)> {
    std::env::vars_os().collect()
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::path::{Path, PathBuf};

    /// The calls that read the environment. Only this file may name them.
    const READS: [&str; 4] = ["env::var", "env::vars", "var_os", "vars_os"];

    fn rust_files(dir: &Path, out: &mut Vec<PathBuf>) {
        for entry in fs::read_dir(dir).expect("read a source directory") {
            let path = entry.expect("read a directory entry").path();
            if path.is_dir() {
                rust_files(&path, out);
            } else if path.extension().is_some_and(|ext| ext == "rs") {
                out.push(path);
            }
        }
    }

    #[test]
    fn only_this_file_reads_the_environment() {
        let src = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
        let door = src.join("settings").join("env.rs");
        let mut files = Vec::new();
        rust_files(&src, &mut files);
        assert!(files.contains(&door), "the scan must reach this file");

        let mut offenders = Vec::new();
        for file in files.iter().filter(|file| **file != door) {
            let text = fs::read_to_string(file).expect("read a source file");
            for read in READS.iter().filter(|read| text.contains(*read)) {
                offenders.push(format!("{} names {read}", file.display()));
            }
        }
        assert!(
            offenders.is_empty(),
            "the environment is read only in settings/env.rs: {offenders:?}"
        );
    }
}
