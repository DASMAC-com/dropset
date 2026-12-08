//! The send log: an append-only record of every transaction the tool sends,
//! at the path the config names.
//!
//! One line per event — the command, the cluster, and what it produced (the
//! vault, each signature, whether it confirmed) — as tab-separated
//! `key=value` pairs, so it greps and diffs without a parser. It is opened
//! before the plan, so a log that cannot be written refuses the command
//! rather than discovering it after a transaction has landed unrecorded.

use crate::cluster::Cluster;
use anyhow::{Context, Result};
use std::fs::{File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

/// An open send log.
pub struct SendLog {
    path: PathBuf,
    file: Mutex<File>,
    cluster: Cluster,
}

impl SendLog {
    /// Open (creating it and its directory if needed) the log at `path` for
    /// appending.
    pub fn open(path: &Path, cluster: Cluster) -> Result<Self> {
        if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
            std::fs::create_dir_all(parent)
                .with_context(|| format!("create the log directory {}", parent.display()))?;
        }
        let file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)
            .with_context(|| format!("open the log {}", path.display()))?;
        Ok(Self {
            path: path.to_path_buf(),
            file: Mutex::new(file),
            cluster,
        })
    }

    /// Where the log lives.
    pub fn path(&self) -> &Path {
        &self.path
    }

    /// Append one `step` line carrying `fields`, flushed to disk before
    /// returning.
    pub fn append(&self, step: &str, fields: &[(&str, &str)]) -> Result<()> {
        let line = format_line(unix_now(), self.cluster, step, fields);
        let mut file = self.file.lock().unwrap_or_else(|e| e.into_inner());
        file.write_all(line.as_bytes())
            .and_then(|()| file.sync_data())
            .with_context(|| format!("append to the log {}", self.path.display()))
    }
}

fn unix_now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

/// One log line. Tabs and newlines in a value are flattened to spaces so a
/// value can never forge a field or a line.
fn format_line(ts: u64, cluster: Cluster, step: &str, fields: &[(&str, &str)]) -> String {
    let clean = |s: &str| s.replace(['\t', '\n', '\r'], " ");
    let mut line = format!("ts={ts}\tcluster={}\tstep={}", cluster.label(), clean(step));
    for (key, value) in fields {
        line.push_str(&format!("\t{}={}", clean(key), clean(value)));
    }
    line.push('\n');
    line
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines_are_one_record_each_and_cannot_be_forged() {
        let line = format_line(
            7,
            Cluster::Mainnet,
            "cancel-quote",
            &[("signature", "sig\tstep=forged\nts=0")],
        );
        assert_eq!(line.matches('\n').count(), 1);
        assert_eq!(line.matches('\t').count(), 3);
        assert!(
            line.starts_with("ts=7\tcluster=mainnet\tstep=cancel-quote"),
            "{line}"
        );
    }

    #[test]
    fn appends_under_a_created_directory() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("nested/admin.log");
        let log = SendLog::open(&path, Cluster::Localnet).unwrap();
        log.append("one", &[]).unwrap();
        log.append("two", &[("status", "confirmed")]).unwrap();
        let body = std::fs::read_to_string(&path).unwrap();
        let lines: Vec<&str> = body.lines().collect();
        assert_eq!(lines.len(), 2, "{body}");
        assert!(lines[1].contains("step=two") && lines[1].ends_with("status=confirmed"));
    }
}
