//! The binary's exit statuses: the one place an exit number is written.
//! Every command and the running node name a variant, and the exit table
//! (`docs/node/writer.md`, "Signals, the stop and the exit codes") lists
//! them in this order.

use std::process::ExitCode;

/// How the binary ends.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Exit {
    /// The command did what it was asked, or the node stopped on a signal.
    Done,
    /// The database could not be reached or logged into, a statement
    /// failed or timed out, or anything unplanned; also an unhealthy
    /// `health` answer and the node ending unexpectedly.
    Failed,
    /// A setting is missing or wrong, or the node's own start failed, a
    /// refused manifest at start included.
    Setting,
    /// The command line is wrong.
    Usage,
    /// The database is behind or ahead of this binary. The deploy tool
    /// (`node_deploy.py`, `DB_STATUS_EXITS`) keys on it for `db status`.
    Version,
    /// The signal to the running node was refused: `reload`, and a
    /// changing command whose change is written all the same.
    Signal,
    /// Validation refused the manifest: `manifest check`, and a changing
    /// command whose result it refused, which then writes nothing.
    Refused,
    /// A panic: the status Rust gives a process whose `main` panicked.
    Panic,
}

impl Exit {
    /// Every variant, in the doc's order.
    #[cfg(test)]
    pub const ALL: [Exit; 8] = [
        Exit::Done,
        Exit::Failed,
        Exit::Setting,
        Exit::Usage,
        Exit::Version,
        Exit::Signal,
        Exit::Refused,
        Exit::Panic,
    ];

    /// The number the process exits with, which a `fatal` line names too.
    pub const fn code(self) -> u8 {
        match self {
            Exit::Done => 0,
            Exit::Failed => 1,
            Exit::Setting => 2,
            Exit::Usage => 3,
            Exit::Version => 4,
            Exit::Signal => 5,
            Exit::Refused => 6,
            Exit::Panic => 101,
        }
    }
}

impl From<Exit> for ExitCode {
    fn from(exit: Exit) -> ExitCode {
        ExitCode::from(exit.code())
    }
}

#[cfg(test)]
mod tests {
    use super::Exit;

    #[test]
    fn each_variant_keeps_its_number() {
        let codes: Vec<(Exit, u8)> = Exit::ALL.iter().map(|e| (*e, e.code())).collect();
        assert_eq!(
            codes,
            vec![
                (Exit::Done, 0),
                (Exit::Failed, 1),
                (Exit::Setting, 2),
                (Exit::Usage, 3),
                (Exit::Version, 4),
                (Exit::Signal, 5),
                (Exit::Refused, 6),
                (Exit::Panic, 101),
            ]
        );
    }
}
