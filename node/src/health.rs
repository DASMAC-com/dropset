//! The health file and `dropset-node health`. The supervisor's loop
//! rewrites `dropset-node.alive` in the run directory every
//! [`WRITE_EVERY`]; the subcommand reads it, prints one line and exits 0
//! when it is fresh, 1 when it is not. A container host can only run a
//! command and read its exit code, so this is how it learns the loop is
//! still turning. See `docs/node/running.md`, "The health check".

use std::ffi::OsString;
use std::fmt;
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::exit::Exit;
use crate::settings;

/// The health file's name, in the run directory.
pub const FILE_NAME: &str = "dropset-node.alive";
/// Written first, then renamed over the file, so a reader never sees half.
const TMP_NAME: &str = "dropset-node.alive.tmp";
/// How often the loop rewrites the file. Not a setting, and not the
/// heartbeat's interval.
pub const WRITE_EVERY: Duration = Duration::from_secs(10);
/// How old the file may be and still count as healthy; written into it.
pub const MAX_AGE_SECS: u64 = 30;
/// The most the check reads; a larger file is invalid.
const READ_LIMIT: usize = 4096;

/// What the file holds: one JSON object on one line.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Alive {
    /// When it was written: Unix time, whole seconds, wall clock.
    pub ts: u64,
    /// The number of the last heartbeat logged.
    pub n: u64,
    pub max_age_secs: u64,
}

impl Alive {
    fn line(&self) -> String {
        format!(
            "{{\"ts\":{},\"n\":{},\"max_age_secs\":{}}}\n",
            self.ts, self.n, self.max_age_secs
        )
    }

    /// The file's contents, or `None` when invalid: not one JSON object,
    /// a field missing or not a whole number of zero or more, or a
    /// `max_age_secs` of 0. Extra fields are ignored.
    pub fn parse(bytes: &[u8]) -> Option<Alive> {
        let value: serde_json::Value = serde_json::from_slice(bytes).ok()?;
        let object = value.as_object()?;
        let field = |name: &str| object.get(name)?.as_u64();
        let alive = Alive {
            ts: field("ts")?,
            n: field("n")?,
            max_age_secs: field("max_age_secs")?,
        };
        (alive.max_age_secs > 0).then_some(alive)
    }
}

/// Whole seconds since the Unix epoch; a clock before it reads 0.
fn unix_secs(at: SystemTime) -> u64 {
    at.duration_since(UNIX_EPOCH)
        .map_or(0, |since| since.as_secs())
}

/// A write that failed, for the `health file failed` line.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct WriteFailed {
    pub path: String,
    pub error: String,
}

/// The writing side, owned by the supervisor's loop.
pub struct HealthFile {
    path: PathBuf,
    tmp: PathBuf,
    every: Duration,
    clock: Box<dyn Fn() -> SystemTime + Send>,
    /// Whether the last write failed; a failure is reported only after
    /// one that worked, or at the first write.
    failing: bool,
}

impl HealthFile {
    /// The file in `run_dir`, rewritten every `WRITE_EVERY`, its `ts`
    /// read from the wall clock.
    pub fn new(run_dir: &Path) -> Self {
        Self::with(run_dir, WRITE_EVERY, SystemTime::now)
    }

    /// As `new`, with the interval and the clock `ts` is read from given,
    /// so a test can run on a short interval or the paused clock.
    pub(crate) fn with(
        run_dir: &Path,
        every: Duration,
        clock: impl Fn() -> SystemTime + Send + 'static,
    ) -> Self {
        Self {
            path: run_dir.join(FILE_NAME),
            tmp: run_dir.join(TMP_NAME),
            every,
            clock: Box::new(clock),
            failing: false,
        }
    }

    /// How long the loop waits between writes.
    pub fn every(&self) -> Duration {
        self.every
    }

    /// Replaces the file whole, naming beat `n`. Returns the failure to
    /// log when this write failed and the one before it did not; nothing
    /// while writes keep failing, nothing when they work again. Nothing is
    /// forced to disk, and a `.tmp` left by a killed node is overwritten.
    pub fn write(&mut self, n: u64) -> Option<WriteFailed> {
        let alive = Alive {
            ts: unix_secs((self.clock)()),
            n,
            max_age_secs: MAX_AGE_SECS,
        };
        let written =
            fs::write(&self.tmp, alive.line()).and_then(|()| fs::rename(&self.tmp, &self.path));
        let was_failing = std::mem::replace(&mut self.failing, written.is_err());
        match written {
            Err(error) if !was_failing => Some(WriteFailed {
                path: self.path.display().to_string(),
                error: error.to_string(),
            }),
            _ => None,
        }
    }
}

/// The check's answer, printed as one plain-text line.
#[derive(Debug)]
pub enum Verdict {
    Healthy {
        n: u64,
        age: u64,
    },
    Stale {
        n: u64,
        age: u64,
        allowed: u64,
    },
    Missing(PathBuf),
    Unreadable(PathBuf, io::Error),
    Invalid(PathBuf),
    /// `DROPSET_NODE_RUN_DIR` is set but empty or not UTF-8, so there is
    /// no file to read; a node would refuse to start with it.
    Setting(String),
}

impl Verdict {
    /// `Done` when healthy, else `Failed`: the check never exits otherwise.
    pub fn exit(&self) -> Exit {
        match self {
            Verdict::Healthy { .. } => Exit::Done,
            _ => Exit::Failed,
        }
    }
}

impl fmt::Display for Verdict {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Verdict::Healthy { n, age } => write!(f, "healthy: beat {n}, {age}s ago"),
            Verdict::Stale { n, age, allowed } => {
                write!(
                    f,
                    "unhealthy: stale: beat {n}, {age}s ago, allowed {allowed}s"
                )
            }
            Verdict::Missing(path) => write!(f, "unhealthy: missing: {}", path.display()),
            Verdict::Unreadable(path, error) => {
                write!(f, "unhealthy: unreadable: {}: {error}", path.display())
            }
            Verdict::Invalid(path) => write!(f, "unhealthy: invalid: {}", path.display()),
            Verdict::Setting(error) => write!(f, "unhealthy: setting: {error}"),
        }
    }
}

/// Reads the file in `run_dir` and judges it at `now`. A `ts` in the
/// future counts as age 0.
pub fn check(run_dir: &Path, now: SystemTime) -> Verdict {
    let path = run_dir.join(FILE_NAME);
    let file = match File::open(&path) {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Verdict::Missing(path),
        Err(error) => return Verdict::Unreadable(path, error),
    };
    let mut bytes = Vec::new();
    // One byte past the limit, so a larger file is seen to be larger.
    let limit = u64::try_from(READ_LIMIT).unwrap_or(u64::MAX) + 1;
    if let Err(error) = file.take(limit).read_to_end(&mut bytes) {
        return Verdict::Unreadable(path, error);
    }
    let alive = match Alive::parse(&bytes) {
        Some(alive) if bytes.len() <= READ_LIMIT => alive,
        _ => return Verdict::Invalid(path),
    };
    let age = unix_secs(now).saturating_sub(alive.ts);
    if age <= alive.max_age_secs {
        Verdict::Healthy { n: alive.n, age }
    } else {
        Verdict::Stale {
            n: alive.n,
            age,
            allowed: alive.max_age_secs,
        }
    }
}

/// `dropset-node health` on an environment snapshot: the run directory
/// from `DROPSET_NODE_RUN_DIR` and nothing else, then the check.
pub fn answer<I>(snapshot: I, now: SystemTime) -> Verdict
where
    I: IntoIterator<Item = (OsString, OsString)>,
{
    match settings::run_dir_from_env(snapshot) {
        Ok(run_dir) => check(&run_dir, now),
        Err(errors) => Verdict::Setting(
            errors
                .iter()
                .map(ToString::to_string)
                .collect::<Vec<_>>()
                .join("; "),
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A fresh directory under the system's temporary one, removed by the
    /// test that made it.
    fn scratch(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("dropset-node-health-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn at(secs: u64) -> SystemTime {
        UNIX_EPOCH + Duration::from_secs(secs)
    }

    fn put(dir: &Path, contents: &[u8]) {
        fs::write(dir.join(FILE_NAME), contents).unwrap();
    }

    #[test]
    fn a_write_replaces_the_file_whole_with_the_fixture_line() {
        let dir = scratch("write");
        // A `.tmp` a killed node left is overwritten.
        fs::write(dir.join(TMP_NAME), "left over").unwrap();
        let mut file = HealthFile::with(&dir, WRITE_EVERY, || at(1_796_288_400));
        assert_eq!(file.write(42), None);
        let text = fs::read_to_string(dir.join(FILE_NAME)).unwrap();
        assert_eq!(text, "{\"ts\":1796288400,\"n\":42,\"max_age_secs\":30}\n");
        assert!(!dir.join(TMP_NAME).exists());
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_failed_write_is_reported_once_then_again_only_after_one_that_worked() {
        let dir = scratch("failing");
        let mut file = HealthFile::with(&dir, WRITE_EVERY, || at(1));
        // A directory where the `.tmp` goes makes every write fail.
        fs::create_dir(dir.join(TMP_NAME)).unwrap();
        let first = file
            .write(0)
            .expect("the first write's failure is reported");
        assert_eq!(first.path, dir.join(FILE_NAME).display().to_string());
        assert!(!first.error.is_empty());
        assert_eq!(file.write(1), None, "not repeated while failing");
        fs::remove_dir(dir.join(TMP_NAME)).unwrap();
        assert_eq!(file.write(2), None, "no line when writes work again");
        fs::create_dir(dir.join(TMP_NAME)).unwrap();
        assert!(file.write(3).is_some(), "reported after one that worked");
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn each_verdict_prints_its_line_and_exit_code() {
        let dir = scratch("verdicts");
        let path = dir.join(FILE_NAME).display().to_string();
        let answer = |now| {
            let verdict = check(&dir, at(now));
            (verdict.to_string(), verdict.exit().code())
        };
        assert_eq!(answer(100), (format!("unhealthy: missing: {path}"), 1));
        put(&dir, br#"{"ts":100,"n":42,"max_age_secs":30}"#);
        assert_eq!(answer(112), ("healthy: beat 42, 12s ago".into(), 0));
        assert_eq!(answer(130), ("healthy: beat 42, 30s ago".into(), 0));
        assert_eq!(
            answer(300),
            ("unhealthy: stale: beat 42, 200s ago, allowed 30s".into(), 1)
        );
        // A `ts` in the future reads as age 0.
        assert_eq!(answer(40), ("healthy: beat 42, 0s ago".into(), 0));
        put(&dir, b"not json");
        assert_eq!(answer(100), (format!("unhealthy: invalid: {path}"), 1));
        fs::remove_file(dir.join(FILE_NAME)).unwrap();
        // A directory in its place opens but cannot be read.
        fs::create_dir(dir.join(FILE_NAME)).unwrap();
        let (line, code) = answer(100);
        assert!(
            line.starts_with(&format!("unhealthy: unreadable: {path}: ")),
            "{line}"
        );
        assert_eq!(code, 1);
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn invalid_is_not_one_object_a_bad_field_or_a_zero_allowance() {
        for bad in [
            &br#"[1,2,3]"#[..],
            br#"{"ts":1,"n":2}"#,
            br#"{"ts":-1,"n":2,"max_age_secs":30}"#,
            br#"{"ts":1.5,"n":2,"max_age_secs":30}"#,
            br#"{"ts":1,"n":"2","max_age_secs":30}"#,
            br#"{"ts":1,"n":2,"max_age_secs":0}"#,
            br#"{"ts":1,"n":2,"max_age_secs":30}{}"#,
        ] {
            assert_eq!(Alive::parse(bad), None, "{}", String::from_utf8_lossy(bad));
        }
        let extra = br#"{"ts":1,"n":2,"max_age_secs":30,"later":"field"}"#;
        assert_eq!(
            Alive::parse(extra),
            Some(Alive {
                ts: 1,
                n: 2,
                max_age_secs: 30
            })
        );
    }

    #[test]
    fn a_file_over_four_kilobytes_is_invalid() {
        let dir = scratch("large");
        let line = br#"{"ts":100,"n":1,"max_age_secs":30}"#;
        // Valid JSON throughout: only its size makes it invalid.
        let mut padded = line.to_vec();
        padded.resize(READ_LIMIT, b' ');
        put(&dir, &padded);
        assert_eq!(check(&dir, at(100)).exit().code(), 0, "exactly the limit");
        padded.push(b' ');
        put(&dir, &padded);
        assert!(matches!(check(&dir, at(100)), Verdict::Invalid(_)));
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn the_answer_reads_the_run_directory_alone() {
        let dir = scratch("answer");
        put(&dir, br#"{"ts":100,"n":7,"max_age_secs":30}"#);
        // No required setting, and an unknown name, change nothing.
        let snapshot = [
            ("DROPSET_NODE_RUN_DIR".into(), dir.clone().into_os_string()),
            ("DROPSET_NODE_NOPE".into(), "x".into()),
        ];
        assert_eq!(
            answer(snapshot, at(101)).to_string(),
            "healthy: beat 7, 1s ago"
        );
        let empty = [("DROPSET_NODE_RUN_DIR".into(), " ".into())];
        let verdict = answer(empty, at(101));
        assert_eq!(
            (verdict.to_string(), verdict.exit().code()),
            (
                "unhealthy: setting: DROPSET_NODE_RUN_DIR is set but empty".into(),
                1
            )
        );
        fs::remove_dir_all(&dir).unwrap();
    }
}
