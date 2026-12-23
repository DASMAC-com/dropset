//! `dropset-node manifest <command>`: the operator's commands on the
//! manifest tables (`docs/node/manifest.md`, "The manifest commands").
//! `help` loads nothing; every other command loads only the database
//! settings, `check` the chain names of the RPC variables too, and first
//! compares the database's version with the binary's, as `db status`
//! does, stopping when they differ. No command migrates, prints a secret
//! or an RPC URL, or contacts a venue or a chain.

mod args;
mod change;
mod output;

use std::collections::BTreeSet;
use std::io::Write;
use std::process::ExitCode;

use serde_json::Value;
use sqlx::{Connection, PgConnection};

use crate::exit::Exit;
use crate::manifest::{store, Table};
use crate::{db, settings};

/// The most `manifest log --limit` takes.
const LOG_MOST: u16 = 1000;
/// The records `manifest log` prints with no `--limit`.
const LOG_DEFAULT: u16 = 20;

/// What the command line asks for.
#[derive(Debug, PartialEq, Eq)]
enum Command {
    Help,
    List {
        active: bool,
        table: Option<Table>,
        json: bool,
    },
    Check {
        json: bool,
    },
    Log {
        limit: u16,
        json: bool,
    },
}

impl Command {
    fn name(&self) -> &'static str {
        match self {
            Command::Help => args::HELP.name,
            Command::List { .. } => args::LIST.name,
            Command::Check { .. } => args::CHECK.name,
            Command::Log { .. } => args::LOG.name,
        }
    }
}

/// The command the words after `manifest` name, or the usage lines to
/// print on standard error: every command's for no command or an unknown
/// one, the command's own for a wrong flag.
fn command(words: &[String]) -> Result<Command, Vec<&'static str>> {
    let Some((name, rest)) = words.split_first() else {
        return Err(args::usage_lines());
    };
    let usage = args::usage_of(name).ok_or_else(args::usage_lines)?;
    let refused = |_| vec![usage.line];
    let parsed = args::parse(usage, rest).map_err(refused)?;
    let json = parsed.has("json");
    let command = match usage.name {
        "help" => Command::Help,
        "list" => Command::List {
            active: parsed.has("active"),
            table: match parsed.value("table") {
                None => None,
                Some(name) => Some(
                    Table::from_name(name)
                        .ok_or(args::Refusal::BadValue("table"))
                        .map_err(refused)?,
                ),
            },
            json,
        },
        "check" => Command::Check { json },
        "log" => Command::Log {
            limit: match parsed.value("limit") {
                None => LOG_DEFAULT,
                Some(text) => args::whole(text)
                    .and_then(|n| u16::try_from(n).ok())
                    .filter(|n| (1..=LOG_MOST).contains(n))
                    .ok_or(args::Refusal::BadValue("limit"))
                    .map_err(refused)?,
            },
            json,
        },
        _ => return Err(args::usage_lines()),
    };
    Ok(command)
}

/// What a command prints and how it ends.
#[derive(Debug, PartialEq)]
pub struct Answer {
    pub out: Vec<String>,
    pub err: Vec<String>,
    pub exit: Exit,
}

impl Answer {
    fn done(out: Vec<String>) -> Answer {
        Answer {
            out,
            err: Vec::new(),
            exit: Exit::Done,
        }
    }

    fn json(object: Value) -> Answer {
        Answer::done(vec![object.to_string()])
    }

    fn failed(name: &str, line: impl std::fmt::Display) -> Answer {
        Answer {
            out: Vec::new(),
            err: vec![format!("dropset-node manifest {name}: {line}")],
            exit: Exit::Failed,
        }
    }

    /// Not `println!`, which panics on a closed stream and would exit 101.
    fn print(self) -> ExitCode {
        let mut out = std::io::stdout().lock();
        for line in &self.out {
            let _ = writeln!(out, "{line}");
        }
        let mut err = std::io::stderr().lock();
        for line in &self.err {
            let _ = writeln!(err, "{line}");
        }
        self.exit.into()
    }
}

/// `dropset-node manifest …`: every word after `manifest`.
pub fn run(words: &[String]) -> ExitCode {
    let command = match command(words) {
        Ok(command) => command,
        Err(lines) => {
            return Answer {
                out: Vec::new(),
                err: lines.into_iter().map(str::to_owned).collect(),
                exit: Exit::Usage,
            }
            .print()
        }
    };
    if command == Command::Help {
        return Answer::done(args::usage_lines().into_iter().map(str::to_owned).collect()).print();
    }
    let rpc_chains = match command {
        Command::Check { .. } => settings::rpc_chains_from_env(settings::env::snapshot()),
        _ => BTreeSet::new(),
    };
    crate::db_command(|opener| async move { answer(&opener, &command, &rpc_chains).await.print() })
}

/// The command's answer from the database: the version check, then the
/// command's read.
async fn answer(opener: &db::Opener, command: &Command, rpc_chains: &BTreeSet<String>) -> Answer {
    let name = command.name();
    match db::status(opener).await {
        Err(err) => return Answer::failed(name, format!("db: {err}")),
        Ok(status) if status.verdict() != db::Verdict::Match => {
            return Answer {
                out: Vec::new(),
                err: vec![format!(
                    "dropset-node manifest {name}: database {}, binary {}, {}",
                    status.database,
                    status.binary,
                    status.verdict().word()
                )],
                exit: Exit::Version,
            }
        }
        Ok(_) => {}
    }
    let mut conn = match db::connect(opener).await {
        Ok(conn) => conn,
        Err(err) => return Answer::failed(name, format!("db: {err}")),
    };
    let answer = read(&mut conn, command, rpc_chains).await;
    // A failed close changes nothing: the rows are read or not.
    let _ = conn.close().await;
    answer.unwrap_or_else(|err| Answer::failed(name, format!("db: {err}")))
}

async fn read(
    conn: &mut PgConnection,
    command: &Command,
    rpc_chains: &BTreeSet<String>,
) -> Result<Answer, db::DbError> {
    Ok(match *command {
        Command::List {
            active,
            table,
            json,
        } => output::list(&store::read(conn).await?, active, table, json),
        Command::Check { json } => output::check(&store::read(conn).await?, rpc_chains, json),
        Command::Log { limit, json } => output::log(&store::changes(conn, limit).await?, json),
        Command::Help => Answer::done(Vec::new()),
    })
}

/// The changing commands' order, for its database test.
#[cfg(test)]
pub(crate) use change::{apply, Flags, Run, LOCK};

/// The answer to a command line, for the database tests: the parse, then
/// the database part as `run` gives it.
#[cfg(test)]
#[allow(clippy::panic, reason = "a test panics to fail")]
pub(crate) async fn answer_to(
    opener: &db::Opener,
    line: &str,
    rpc_chains: &BTreeSet<String>,
) -> Answer {
    let words: Vec<String> = line.split_whitespace().map(str::to_owned).collect();
    match command(&words) {
        Ok(command) => answer(opener, &command, rpc_chains).await,
        Err(lines) => panic!("{line}: refused: {lines:?}"),
    }
}

#[cfg(test)]
#[allow(clippy::indexing_slicing, reason = "a test panics to fail")]
mod tests {
    use super::*;

    fn parse(line: &str) -> Result<Command, Vec<&'static str>> {
        let words: Vec<String> = line.split_whitespace().map(str::to_owned).collect();
        command(&words)
    }

    #[test]
    fn each_command_parses_its_flags() {
        assert_eq!(parse("help"), Ok(Command::Help));
        assert_eq!(
            parse("list --table market --active"),
            Ok(Command::List {
                active: true,
                table: Some(Table::Market),
                json: false
            })
        );
        assert_eq!(parse("check --json"), Ok(Command::Check { json: true }));
        assert_eq!(
            parse("log"),
            Ok(Command::Log {
                limit: 20,
                json: false
            })
        );
        assert_eq!(
            parse("log --json --limit 1000"),
            Ok(Command::Log {
                limit: 1000,
                json: true
            })
        );
    }

    #[test]
    fn no_command_or_an_unknown_one_prints_every_usage_line() {
        for line in ["", "lists", "List", "--json", "db status"] {
            assert_eq!(parse(line), Err(args::usage_lines()), "{line:?}");
        }
    }

    #[test]
    fn a_wrong_flag_or_value_prints_the_commands_own_line() {
        let list = vec![args::LIST.line];
        for line in [
            "list --table manifest_market",
            "list --table",
            "list --table=market",
            "list extra",
            "list --json --json",
        ] {
            assert_eq!(parse(line), Err(list.clone()), "{line}");
        }
        let log = vec![args::LOG.line];
        for line in [
            "log --limit 0",
            "log --limit 1001",
            "log --limit -1",
            "log --limit 2e1",
            "log --active",
        ] {
            assert_eq!(parse(line), Err(log.clone()), "{line}");
        }
        assert_eq!(parse("help --json"), Err(vec![args::HELP.line]));
        assert_eq!(parse("check --active"), Err(vec![args::CHECK.line]));
    }

    #[test]
    fn a_failure_names_its_command() {
        let answer = Answer::failed("list", "db: refused");
        assert_eq!(answer.err, ["dropset-node manifest list: db: refused"]);
        assert_eq!(answer.exit, Exit::Failed);
    }
}
