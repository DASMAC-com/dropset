//! The order every changing command runs in (`docs/node/manifest.md`,
//! "The changing commands"): in one transaction, the manifest lock, the
//! read, the command's change to the rows in memory, validation, the
//! writes and their change records; then the commit and the reload
//! signal. The adding, changing and import commands each hand [`apply`]
//! their change; the flags, the lines and the exits are the same for all.

use std::collections::{BTreeMap, BTreeSet};

use serde_json::{json, Value};
use sqlx::{Connection, PgConnection};

use super::args::{switch, valued, Flag, Parsed, Refusal};
use super::Answer;
use crate::db::DbError;
use crate::exit::Exit;
use crate::manifest::columns::entry;
use crate::manifest::rows::{ManifestRows, Row};
use crate::manifest::store::{self, refusal_lines, ChangeRecord, Tx};
use crate::manifest::{validate, Table};
use crate::pid_file::Signalled;

/// The flags every changing command takes beside its own, for its usage
/// table: `[--dry-run] [--no-reload] [--note <text>] [--json]`.
pub const FLAGS: [Flag; 4] = [
    switch("dry-run"),
    switch("no-reload"),
    valued("note"),
    switch("json"),
];

/// The most characters `--note` takes.
pub const NOTE_MOST: usize = 200;

/// The transaction-level advisory lock every changing command takes first,
/// so two never interleave: `manifest` in ASCII.
pub const LOCK: i64 = 0x6d61_6e69_6665_7374;

/// What a second command prints when the first holds the lock past the
/// statement limit.
const BUSY: &str = "another manifest command is running";

/// The PostgreSQL codes a lock wait ends with: a statement cancelled by
/// `statement_timeout`, and a lock not had within a `lock_timeout` the
/// server or the role may set.
const WAIT_ENDED: [&str; 2] = ["57014", "55P03"];

/// The common flags, parsed.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Flags {
    pub dry_run: bool,
    pub no_reload: bool,
    pub note: Option<String>,
    pub json: bool,
}

/// The common flags from a command line its usage parsed; a note that is
/// empty, holds a line break or a control character, or runs past
/// [`NOTE_MOST`] is refused.
pub fn flags(parsed: &Parsed) -> Result<Flags, Refusal> {
    let note = match parsed.value("note") {
        None => None,
        Some(text)
            if !text.trim().is_empty()
                && text.chars().count() <= NOTE_MOST
                && !text.chars().any(char::is_control) =>
        {
            Some(text.to_owned())
        }
        Some(_) => return Err(Refusal::BadValue("note")),
    };
    Ok(Flags {
        dry_run: parsed.has("dry-run"),
        no_reload: parsed.has("no-reload"),
        note,
        json: parsed.has("json"),
    })
}

/// One run of a changing command: its name as typed, its flags, and the
/// chain names of the `DROPSET_NODE_RPC_<CHAIN>` variables that are set
/// and not empty, which validation reads.
#[derive(Debug)]
pub struct Run<'a> {
    pub name: &'static str,
    pub flags: &'a Flags,
    pub rpc_chains: &'a BTreeSet<String>,
}

/// One row the run adds (no `before`), changes, or clears (no `after`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Changed<'a> {
    before: Option<Row<'a>>,
    after: Option<Row<'a>>,
}

impl Changed<'_> {
    fn row(&self) -> Option<Row<'_>> {
        self.after.or(self.before)
    }
}

/// What became of the reload signal.
#[derive(Debug, PartialEq, Eq)]
enum Signal {
    /// The node was signalled, there was none, or the signal was refused.
    Tried(Signalled),
    /// `--no-reload`.
    NoReload,
    /// `--dry-run`: nothing was written, so there is nothing to read.
    DryRun,
}

/// Runs the change on `conn` in the order the module names, `edit` making
/// it on a copy of the rows read; an `Err` from `edit` is the answer, and
/// nothing is written. `signal` is called only after a commit, without
/// `--no-reload`. Every answer that writes nothing rolls back before it
/// returns, so the lock is free when `apply` is; a database failure is the
/// `Err`, its transaction rolled back when dropped.
pub async fn apply<E, S>(
    conn: &mut PgConnection,
    run: &Run<'_>,
    edit: E,
    signal: S,
) -> Result<Answer, DbError>
where
    E: FnOnce(&mut ManifestRows) -> Result<(), Answer>,
    S: FnOnce() -> Signalled,
{
    let mut tx = conn.begin().await.map_err(|source| DbError::Read {
        what: "a transaction",
        source,
    })?;
    if let Err(error) = sqlx::query("SELECT pg_advisory_xact_lock($1)")
        .bind(LOCK)
        .execute(&mut *tx)
        .await
    {
        return match &error {
            sqlx::Error::Database(e)
                if e.code()
                    .is_some_and(|code| WAIT_ENDED.contains(&code.as_ref())) =>
            {
                stop(tx, Answer::failed(run.name, BUSY)).await
            }
            _ => Err(DbError::Read {
                what: "the manifest lock",
                source: error,
            }),
        };
    }
    let before = store::read_in(&mut tx).await?;
    let mut after = before.clone();
    if let Err(answer) = edit(&mut after) {
        return stop(tx, answer).await;
    }
    if let Err(violations) = validate(&after, run.rpc_chains) {
        return stop(
            tx,
            refused(run, before.revision, refusal_lines(&violations)),
        )
        .await;
    }
    let changes = changes(&before, &after);
    // Only a fee or a retention row is cleared: any other found before a
    // write, so the run is a refusal, not a failed write.
    let kept = changes.iter().find_map(|c| match (c.before, c.after) {
        (Some(Row::Fee(_) | Row::Retention(_)), None) => None,
        (Some(row), None) => Some(row),
        _ => None,
    });
    if let Some(row) = kept {
        let line = format!(
            "{} {}: only a fee or a retention row is cleared",
            row.table(),
            row.key()
        );
        return stop(tx, Answer::failed(run.name, line)).await;
    }
    write(&mut tx, run, &changes).await?;
    let revision = store::revision_in(&mut tx).await?;
    let signal = if run.flags.dry_run {
        tx.rollback().await.map_err(ended("rollback"))?;
        Signal::DryRun
    } else {
        tx.commit().await.map_err(ended("commit"))?;
        if run.flags.no_reload {
            Signal::NoReload
        } else {
            Signal::Tried(signal())
        }
    };
    Ok(answer(run, revision, &changes, &signal))
}

/// Rolls back a run that writes nothing, freeing the lock, then answers.
async fn stop(tx: Tx<'_>, answer: Answer) -> Result<Answer, DbError> {
    tx.rollback().await.map_err(ended("rollback"))?;
    Ok(answer)
}

fn ended(what: &'static str) -> impl FnOnce(sqlx::Error) -> DbError {
    move |source| DbError::Write {
        table: "manifest",
        key: what.to_owned(),
        source,
    }
}

/// Every row that differs between the two, table by table in validation's
/// order and by key within a table. A row whose columns are the same is
/// not a change; a fee's `created_at` is not a column here.
fn changes<'a>(before: &'a ManifestRows, after: &'a ManifestRows) -> Vec<Changed<'a>> {
    let mut list = Vec::new();
    for table in Table::ALL {
        let keyed = |rows: &'a ManifestRows| -> BTreeMap<String, Row<'a>> {
            rows.of(table).into_iter().map(|r| (r.key(), r)).collect()
        };
        let (old, new) = (keyed(before), keyed(after));
        let keys: BTreeSet<&String> = old.keys().chain(new.keys()).collect();
        for key in keys {
            let changed = Changed {
                before: old.get(key).copied(),
                after: new.get(key).copied(),
            };
            let same = match (changed.before, changed.after) {
                (Some(b), Some(a)) => entry(b).object() == entry(a).object(),
                _ => false,
            };
            if !same {
                list.push(changed);
            }
        }
    }
    list
}

/// The writes and a change record for each: adds and changes in table
/// order, so a row's parents exist first, then clears in reverse, so its
/// children are gone first. Only a fee or a retention row is cleared.
async fn write(tx: &mut Tx<'_>, run: &Run<'_>, changes: &[Changed<'_>]) -> Result<(), DbError> {
    let batch = store::batch(tx).await?;
    for change in changes {
        store::record(
            tx,
            &batch,
            &ChangeRecord {
                command: run.name,
                before: change.before,
                after: change.after,
                build: crate::build(),
                note: run.flags.note.as_deref(),
            },
        )
        .await?;
        match (change.before, change.after) {
            (None, Some(row)) => store::insert(tx, row).await?,
            (Some(_), Some(row)) => store::update(tx, row).await?,
            _ => {}
        }
    }
    for change in changes.iter().rev() {
        match (change.before, change.after) {
            (Some(Row::Fee(fee)), None) => store::delete_fee(tx, fee).await?,
            (Some(Row::Retention(rule)), None) => store::delete_retention(tx, rule).await?,
            (Some(row), None) => {
                return Err(DbError::Write {
                    table: row.table().as_str(),
                    key: row.key(),
                    source: sqlx::Error::InvalidArgument(
                        "only a fee or a retention row is cleared".to_owned(),
                    ),
                })
            }
            _ => {}
        }
    }
    Ok(())
}

/// The JSON object of a run that ends with nothing written.
fn unwritten(run: &Run<'_>, revision: u64, errors: &[String]) -> Answer {
    Answer::json(json!({
        "command": run.name,
        "revision": revision,
        "dry_run": run.flags.dry_run,
        "changes": [],
        "signal": "skipped",
        "errors": errors,
    }))
}

/// A run that found nothing to write: its one line, or the JSON object
/// with no changes.
pub(super) fn unchanged(run: &Run<'_>, revision: u64, line: String) -> Answer {
    if run.flags.json {
        unwritten(run, revision, &[])
    } else {
        Answer::done(vec![line])
    }
}

/// A refusal: every error, the violations as `validate` writes them, then
/// the refusal, on standard error, or the JSON object with them.
pub(super) fn refused(run: &Run<'_>, revision: u64, errors: Vec<String>) -> Answer {
    if run.flags.json {
        let mut answer = unwritten(run, revision, &errors);
        answer.exit = Exit::Refused;
        return answer;
    }
    let mut err = errors;
    err.push("refused: nothing was written".to_owned());
    Answer {
        out: Vec::new(),
        err,
        exit: Exit::Refused,
    }
}

/// A run's text lines, or its JSON object, and its exit: `Signal` when the
/// signal was refused, the change written all the same.
fn answer(run: &Run<'_>, revision: u64, changes: &[Changed<'_>], signal: &Signal) -> Answer {
    // The signal line, its JSON word, and the exit: `Signal` puts the line
    // on standard error, as `reload` does.
    let (line, word, exit) = match signal {
        Signal::Tried(Signalled::Sent { pid }) => (
            Some(format!("signalled the node, pid {pid}")),
            "sent",
            Exit::Done,
        ),
        Signal::Tried(Signalled::NoNode) => (
            Some("no running node; the manifest is read at the next start".to_owned()),
            "no_node",
            Exit::Done,
        ),
        Signal::Tried(Signalled::Refused {
            pid: Some(pid),
            error,
        }) => (
            Some(format!("could not signal the node, pid {pid}: {error}")),
            "refused",
            Exit::Signal,
        ),
        // The pid file could not be read, so there is no pid to name.
        Signal::Tried(Signalled::Refused { pid: None, error }) => (
            Some(format!("could not signal the node: {error}")),
            "refused",
            Exit::Signal,
        ),
        Signal::NoReload => (
            Some("not signalled (--no-reload)".to_owned()),
            "skipped",
            Exit::Done,
        ),
        Signal::DryRun => (None, "skipped", Exit::Done),
    };
    let mut answer = if run.flags.json {
        let list: Vec<Value> = changes
            .iter()
            .filter_map(|change| {
                let row = change.row()?;
                Some(json!({
                    "table": row.table().as_str(),
                    "key": row.key(),
                    "before": change.before.map(|r| entry(r).object()),
                    "after": change.after.map(|r| entry(r).object()),
                }))
            })
            .collect();
        Answer::json(json!({
            "command": run.name,
            "revision": revision,
            "dry_run": run.flags.dry_run,
            "changes": list,
            "signal": word,
            "errors": [],
        }))
    } else {
        let mut out: Vec<String> = changes.iter().flat_map(lines).collect();
        out.push(format!("revision {revision}"));
        if exit == Exit::Done {
            out.extend(line.clone());
        }
        if run.flags.dry_run {
            out.push("dry run: nothing was written".to_owned());
        }
        Answer::done(out)
    };
    if exit != Exit::Done {
        answer.err.extend(line);
        answer.exit = exit;
    }
    answer
}

/// A change's lines: `added <table> <key>` and the addresses its key does
/// not hold, `cleared <table> <key>`, or a
/// `changed <table> <key>: <column> <before> -> <after>` line per column.
fn lines(change: &Changed<'_>) -> Vec<String> {
    let Some(row) = change.row() else {
        return Vec::new();
    };
    let (table, key) = (row.table(), row.key());
    match (change.before, change.after) {
        (None, _) => {
            let mut lines = vec![format!("added {table} {key}")];
            match row {
                Row::Token(token) => lines.push(format!("  address {}", token.address)),
                Row::Venue(venue) => lines.extend(
                    venue
                        .contracts
                        .iter()
                        .map(|(name, address)| format!("  contract {name} {address}")),
                ),
                _ => {}
            }
            lines
        }
        (Some(_), None) => vec![format!("cleared {table} {key}")],
        (Some(before), Some(after)) => {
            let (was, now) = (entry(before), entry(after));
            was.columns
                .iter()
                .zip(&now.columns)
                .filter(|((_, a), (_, b))| a != b)
                .map(|((name, a), (_, b))| {
                    format!("changed {table} {key}: {name} {} -> {}", word(a), word(b))
                })
                .collect()
        }
    }
}

/// A column's value as a line prints it: text bare, anything else as JSON.
pub(super) fn word(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::super::args::{parse, Usage};
    use super::*;
    use crate::manifest::loadable;
    use crate::manifest::rows::AssetRow;

    const TRY: Usage = Usage {
        name: "try",
        line: "usage: try [--dry-run] [--no-reload] [--note <text>] [--json]",
        flags: &[],
        common: &FLAGS,
    };

    fn parsed(line: &str) -> Result<Flags, Refusal> {
        let words: Vec<String> = line.split_whitespace().map(str::to_owned).collect();
        flags(&parse(&TRY, &words)?)
    }

    fn run(flags: &Flags) -> Run<'_> {
        static NONE: BTreeSet<String> = BTreeSet::new();
        Run {
            name: "try",
            flags,
            rpc_chains: &NONE,
        }
    }

    #[test]
    fn the_common_flags_parse_and_a_bad_note_is_refused() {
        assert_eq!(parsed(""), Ok(Flags::default()));
        assert_eq!(
            parsed("--note paused --json --no-reload --dry-run"),
            Ok(Flags {
                dry_run: true,
                no_reload: true,
                note: Some("paused".to_owned()),
                json: true,
            })
        );
        let longest = "n".repeat(NOTE_MOST);
        assert_eq!(
            flags(&parse(&TRY, &["--note".to_owned(), longest.clone()]).expect("parses"))
                .map(|f| f.note),
            Ok(Some(longest))
        );
        for bad in ["n".repeat(NOTE_MOST + 1), " ".to_owned(), "a\nb".to_owned()] {
            let parsed = parse(&TRY, &["--note".to_owned(), bad.clone()]).expect("parses");
            assert_eq!(flags(&parsed), Err(Refusal::BadValue("note")), "{bad:?}");
        }
        assert_eq!(parsed("--note"), Err(Refusal::NoValue("note")));
        assert_eq!(
            parsed("--dry-run --dry-run"),
            Err(Refusal::Repeated("dry-run"))
        );
    }

    /// The loadable rows, and a copy with an asset added, a market switched
    /// off and the first fee cleared.
    fn edited() -> (ManifestRows, ManifestRows, String, String) {
        let before = loadable();
        let mut after = before.clone();
        after.assets.push(AssetRow {
            symbol: "ZZZ".to_owned(),
        });
        let market = after.markets.first_mut().expect("a market");
        market.active = false;
        let id = market.id.clone();
        let fee = after.fees.remove(0).key();
        (before, after, id, fee)
    }

    #[test]
    fn a_change_is_each_row_that_differs_in_table_order() {
        let (before, after, id, fee) = edited();
        let found: Vec<String> = changes(&before, &after).iter().flat_map(lines).collect();
        assert_eq!(
            found,
            [
                "added asset ZZZ".to_owned(),
                format!("changed market {id}: active true -> false"),
                format!("cleared fee {fee}"),
            ]
        );
        assert!(changes(&before, &before.clone()).is_empty());
    }

    #[test]
    fn an_added_row_shows_the_addresses_its_key_does_not_hold() {
        let rows = loadable();
        let added = |row| {
            lines(&Changed {
                before: None,
                after: Some(row),
            })
        };
        let token = &rows.tokens[0];
        assert_eq!(
            added(Row::Token(token)),
            [
                format!("added token {}", token.key()),
                format!("  address {}", token.address),
            ]
        );
        let venue = rows.venues.iter().find(|v| v.name == "orca-solana");
        let venue = venue.expect("orca");
        assert_eq!(
            added(Row::Venue(venue)),
            [
                "added venue orca-solana".to_owned(),
                format!("  contract program {}", venue.contracts["program"]),
            ]
        );
        assert_eq!(added(Row::Chain(&rows.chains[0])).len(), 1);
    }

    #[test]
    fn the_text_lines_end_with_the_revision_and_the_signal() {
        let (before, after, _, _) = edited();
        let found = changes(&before, &after);
        let plain = Flags::default();
        let sent = answer(
            &run(&plain),
            9,
            &found,
            &Signal::Tried(Signalled::Sent { pid: 42 }),
        );
        assert_eq!(sent.exit, Exit::Done);
        assert_eq!(sent.out[3..], ["revision 9", "signalled the node, pid 42"]);
        let none = answer(&run(&plain), 9, &[], &Signal::Tried(Signalled::NoNode));
        assert_eq!(
            none.out,
            [
                "revision 9",
                "no running node; the manifest is read at the next start"
            ]
        );
        let held = answer(&run(&plain), 9, &[], &Signal::NoReload);
        assert_eq!(held.out, ["revision 9", "not signalled (--no-reload)"]);

        let refused = answer(
            &run(&plain),
            9,
            &[],
            &Signal::Tried(Signalled::Refused {
                pid: Some(7),
                error: "Operation not permitted".to_owned(),
            }),
        );
        assert_eq!(refused.exit, Exit::Signal);
        assert_eq!(refused.out, ["revision 9"]);
        assert_eq!(
            refused.err,
            ["could not signal the node, pid 7: Operation not permitted"]
        );
        let unread = answer(
            &run(&plain),
            9,
            &[],
            &Signal::Tried(Signalled::Refused {
                pid: None,
                error: "Permission denied".to_owned(),
            }),
        );
        assert_eq!(unread.exit, Exit::Signal);
        assert_eq!(unread.err, ["could not signal the node: Permission denied"]);

        let dry = Flags {
            dry_run: true,
            ..Flags::default()
        };
        let dry = answer(&run(&dry), 9, &[], &Signal::DryRun);
        assert_eq!(dry.out, ["revision 9", "dry run: nothing was written"]);
    }

    #[test]
    fn the_json_object_holds_each_change_and_the_signal() {
        let (before, after, id, _) = edited();
        let found = changes(&before, &after);
        let flags = Flags {
            json: true,
            dry_run: true,
            ..Flags::default()
        };
        let dry = answer(&run(&flags), 3, &found, &Signal::DryRun);
        assert_eq!(dry.out.len(), 1);
        let object: Value = serde_json::from_str(&dry.out[0]).expect("json");
        assert_eq!(object["command"], "try");
        assert_eq!(object["revision"], 3);
        assert_eq!(object["dry_run"], true);
        assert_eq!(object["signal"], "skipped");
        assert_eq!(object["errors"], json!([]));
        assert_eq!(
            object["changes"][0],
            json!({"table": "asset", "key": "ZZZ", "before": null, "after": {"symbol": "ZZZ"}})
        );
        assert_eq!(object["changes"][1]["key"], id);
        assert_eq!(object["changes"][1]["before"]["active"], true);
        assert_eq!(object["changes"][1]["after"]["active"], false);
        assert_eq!(object["changes"][2]["after"], Value::Null);
    }

    #[test]
    fn the_json_signal_names_each_outcome() {
        let flags = Flags {
            json: true,
            ..Flags::default()
        };
        let refused = Signal::Tried(Signalled::Refused {
            pid: Some(7),
            error: "Operation not permitted".to_owned(),
        });
        for (signal, word, exit) in [
            (
                Signal::Tried(Signalled::Sent { pid: 42 }),
                "sent",
                Exit::Done,
            ),
            (Signal::Tried(Signalled::NoNode), "no_node", Exit::Done),
            (refused, "refused", Exit::Signal),
            (Signal::NoReload, "skipped", Exit::Done),
        ] {
            let got = answer(&run(&flags), 5, &[], &signal);
            assert_eq!(got.exit, exit, "{word}");
            assert_eq!(got.out.len(), 1, "{word}");
            let object: Value = serde_json::from_str(&got.out[0]).expect("json");
            assert_eq!(object["signal"], word);
            assert_eq!(object["dry_run"], false);
            // A refused signal's line goes to standard error beside the object.
            let err: &[&str] = if exit == Exit::Signal {
                &["could not signal the node, pid 7: Operation not permitted"]
            } else {
                &[]
            };
            assert_eq!(got.err, err, "{word}");
        }
    }

    #[test]
    fn a_refusal_prints_every_violation_then_the_refusal() {
        let mut rows = loadable();
        rows.markets[0].venue = "nowhere".to_owned();
        let violations = match validate(&rows, &BTreeSet::new()) {
            Err(violations) => violations,
            Ok(_) => panic!("refused"),
        };
        let plain = Flags::default();
        let text = refused(&run(&plain), 4, refusal_lines(&violations));
        assert_eq!(text.exit, Exit::Refused);
        assert!(text.out.is_empty());
        let (last, lines) = text.err.split_last().expect("lines");
        assert_eq!(last, "refused: nothing was written");
        assert_eq!(lines, refusal_lines(&violations).as_slice());

        let flags = Flags {
            json: true,
            ..Flags::default()
        };
        let json = refused(&run(&flags), 4, refusal_lines(&violations));
        assert_eq!(json.exit, Exit::Refused);
        let object: Value = serde_json::from_str(&json.out[0]).expect("json");
        assert_eq!(object["errors"], json!(refusal_lines(&violations)));
        assert_eq!(object["changes"], json!([]));
    }
}
