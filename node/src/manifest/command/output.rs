//! What the reading commands print, as text or as one JSON object, from
//! rows already read: no I/O here, so the tests need no database.

use std::collections::BTreeSet;

use serde_json::{json, Value};

use super::Answer;
use crate::exit::Exit;
use crate::manifest::columns::{entries, Entry};
use crate::manifest::rows::ManifestRows;
use crate::manifest::store::{refusal_lines, ChangeEntry};
use crate::manifest::{validate, Table};

/// `manifest list`'s rows: every table, or the one named; with `active`,
/// no venue that is off and no market that is off or whose venue is.
fn listed(rows: &ManifestRows, active: bool, only: Option<Table>) -> Vec<(Table, Vec<Entry>)> {
    let off_venues: BTreeSet<&str> = rows
        .venues
        .iter()
        .filter(|venue| !venue.active)
        .map(|venue| venue.name.as_str())
        .collect();
    let markets_off: BTreeSet<&str> = rows
        .markets
        .iter()
        .filter(|market| !market.active || off_venues.contains(market.venue.as_str()))
        .map(|market| market.id.as_str())
        .collect();
    Table::ALL
        .into_iter()
        .filter(|table| only.is_none_or(|only| only == *table))
        .map(|table| {
            let mut list = entries(rows, table);
            if active {
                list.retain(|entry| match table {
                    Table::Venue => !entry.off,
                    Table::Market => !markets_off.contains(entry.key.as_str()),
                    _ => true,
                });
            }
            (table, list)
        })
        .collect()
}

/// `manifest list`: the revision, then each table's count and rows.
pub fn list(rows: &ManifestRows, active: bool, only: Option<Table>, as_json: bool) -> Answer {
    let tables = listed(rows, active, only);
    if as_json {
        let tables: serde_json::Map<String, Value> = tables
            .iter()
            .map(|(table, list)| {
                let objects: Vec<Value> = list.iter().map(Entry::object).collect();
                (table.as_str().to_owned(), Value::Array(objects))
            })
            .collect();
        return Answer::json(json!({
            "command": "list",
            "revision": rows.revision,
            "tables": tables,
            "errors": [],
        }));
    }
    let mut out = vec![format!("revision {}", rows.revision)];
    for (table, list) in tables {
        out.push(format!("{table} ({})", list.len()));
        out.extend(list.iter().map(|entry| format!("  {}", entry.line())));
    }
    Answer::done(out)
}

/// `manifest check`: the rows validated with this shell's chain names.
pub fn check(rows: &ManifestRows, rpc_chains: &BTreeSet<String>, as_json: bool) -> Answer {
    match validate(rows, rpc_chains) {
        Ok(manifest) => {
            let markets: usize = manifest.venues.values().map(|v| v.markets.len()).sum();
            let venues = manifest.venues.len();
            if as_json {
                let left_out: Vec<Value> = manifest
                    .left_out
                    .iter()
                    .map(|row| json!({"table": row.table.as_str(), "key": row.key}))
                    .collect();
                return Answer::json(json!({
                    "command": "check",
                    "revision": rows.revision,
                    "markets": markets,
                    "venues": venues,
                    "left_out": left_out,
                    "errors": [],
                }));
            }
            let mut out = vec![format!(
                "ok: revision {}, {markets} markets on {venues} venues",
                rows.revision
            )];
            out.extend(
                manifest
                    .left_out
                    .iter()
                    .map(|row| format!("row left out: {} {}", row.table, row.key)),
            );
            Answer::done(out)
        }
        Err(violations) => {
            let errors = refusal_lines(&violations);
            if as_json {
                let mut answer = Answer::json(json!({
                    "command": "check",
                    "revision": rows.revision,
                    "errors": errors,
                }));
                answer.exit = Exit::Refused;
                return answer;
            }
            let mut err = errors;
            err.push("refused: the node would not load this manifest".to_owned());
            Answer {
                out: Vec::new(),
                err,
                exit: Exit::Refused,
            }
        }
    }
}

/// `manifest log`: one line per change record, newest first.
pub fn log(changes: &[ChangeEntry], as_json: bool) -> Answer {
    if as_json {
        let list: Vec<Value> = changes
            .iter()
            .map(|c| {
                json!({
                    "id": c.id,
                    "at": c.at,
                    "command": c.command,
                    "table": c.table,
                    "key": c.key,
                    "change": c.kind,
                    "note": c.note,
                })
            })
            .collect();
        return Answer::json(json!({
            "command": "log",
            "revision": changes.first().map_or(0, |c| c.id),
            "changes": list,
            "errors": [],
        }));
    }
    Answer::done(
        changes
            .iter()
            .map(|c| {
                let line = format!(
                    "{} {} {} {} {} {}",
                    c.id, c.at, c.command, c.table, c.key, c.kind
                );
                match &c.note {
                    Some(note) => format!("{line} {note}"),
                    None => line,
                }
            })
            .collect(),
    )
}

#[cfg(test)]
#[allow(
    clippy::arithmetic_side_effects,
    clippy::expect_used,
    clippy::indexing_slicing,
    clippy::panic,
    reason = "a test panics to fail"
)]
mod tests {
    use super::*;
    use crate::manifest::cases::{fee, fixture, rule, venue};
    use crate::manifest::loadable;

    fn chains(names: &[&str]) -> BTreeSet<String> {
        names.iter().map(|name| (*name).to_owned()).collect()
    }

    /// The fixture's chain names, so it validates.
    fn every_chain(rows: &ManifestRows) -> BTreeSet<String> {
        rows.chains.iter().map(|chain| chain.name.clone()).collect()
    }

    #[test]
    fn list_prints_each_table_its_count_and_rows() {
        let rows = ManifestRows {
            revision: 7,
            ..loadable()
        };
        let answer = list(&rows, false, None, false);
        assert_eq!(answer.exit, Exit::Done);
        assert_eq!(answer.out[0], "revision 7");
        let headers: Vec<&str> = answer
            .out
            .iter()
            .filter(|line| !line.starts_with("  ") && !line.starts_with("revision"))
            .map(String::as_str)
            .collect();
        let expected: Vec<String> = Table::ALL
            .into_iter()
            .map(|table| format!("{table} ({})", entries(&rows, table).len()))
            .collect();
        assert_eq!(headers, expected);
        let rows_printed = answer.out.iter().filter(|l| l.starts_with("  ")).count();
        let rows_held: usize = Table::ALL
            .into_iter()
            .map(|t| entries(&rows, t).len())
            .sum();
        assert_eq!(rows_printed, rows_held);
    }

    #[test]
    fn a_row_line_is_its_key_and_set_columns_and_off() {
        let mut rows = fixture();
        let venue = rows.venues.first_mut().expect("a venue");
        venue.active = false;
        venue.depth = None;
        let name = venue.name.clone();
        let entry = entries(&rows, Table::Venue).remove(0);
        let line = entry.line();
        assert!(
            line.starts_with(&format!("{name} name={name} exchange=")),
            "{line}"
        );
        assert!(line.ends_with(" off"), "{line}");
        assert!(!line.contains("depth="), "{line}");
        assert!(!line.contains("active"), "{line}");
        // The JSON object keeps every column, unset ones as null.
        let object = entry.object();
        assert_eq!(object["depth"], Value::Null);
        assert_eq!(object["active"], Value::Bool(false));
    }

    #[test]
    fn a_token_and_retention_row_take_validations_key() {
        let rows = fixture();
        let token = &rows.tokens[0];
        assert_eq!(
            entries(&rows, Table::Token)[0].key,
            format!("{}@{}", token.asset, token.chain)
        );
        for entry in entries(&rows, Table::Retention) {
            assert!(entry.key.contains('/'), "{}", entry.key);
        }
    }

    #[test]
    fn active_leaves_out_what_is_off_and_one_table_is_one_table() {
        let mut rows = fixture();
        let venue = rows.venues[0].name.clone();
        rows.venues[0].active = false;
        let on_that_venue = rows.markets.iter().filter(|m| m.venue == venue).count();
        let answer = list(&rows, true, Some(Table::Market), false);
        assert_eq!(
            answer.out.len(),
            2 + rows.markets.len() - on_that_venue,
            "{:?}",
            answer.out
        );
        assert_eq!(
            answer.out[1],
            format!("market ({})", rows.markets.len() - on_that_venue)
        );
        let venues = list(&rows, true, Some(Table::Venue), false);
        assert!(
            venues.out.iter().all(|line| !line.contains(&venue)),
            "{:?}",
            venues.out
        );
    }

    #[test]
    fn list_as_json_is_one_object() {
        let rows = fixture();
        let answer = list(&rows, false, Some(Table::Asset), true);
        assert_eq!(answer.out.len(), 1);
        let object: Value = serde_json::from_str(&answer.out[0]).expect("json");
        assert_eq!(object["command"], "list");
        assert_eq!(object["revision"], rows.revision);
        assert_eq!(object["errors"], json!([]));
        assert_eq!(
            object["tables"]["asset"].as_array().map(Vec::len),
            Some(rows.assets.len())
        );
        assert!(object["tables"].get("market").is_none());
    }

    /// The loadable rows with a switched-off venue whose exchange this
    /// binary does not know, and a fee and a retention row on it, which
    /// validation leaves out rather than refuses.
    fn with_rows_left_out() -> ManifestRows {
        let mut rows = loadable();
        let mut newdex = venue("newdex", None);
        newdex.active = false;
        rows.venues.push(newdex);
        rows.fees.push(fee("newdex", None, 1_000_000));
        rows.retention.push(rule(Some("newdex"), 0, "all", None));
        rows
    }

    #[test]
    fn a_good_check_names_its_counts_and_each_row_left_out() {
        let rows = with_rows_left_out();
        let chains = every_chain(&rows);
        let text = check(&rows, &chains, false);
        assert_eq!(text.exit, Exit::Done, "{:?}", text.err);
        assert_eq!(
            text.out,
            [
                "ok: revision 12, 6 markets on 5 venues",
                "row left out: fee newdex",
                "row left out: retention newdex/0",
            ]
        );
        let json = check(&rows, &chains, true);
        assert_eq!(json.exit, Exit::Done);
        let object: Value = serde_json::from_str(&json.out[0]).expect("json");
        assert_eq!(
            object,
            json!({
                "command": "check",
                "revision": 12,
                "markets": 6,
                "venues": 5,
                "left_out": [
                    {"table": "fee", "key": "newdex"},
                    {"table": "retention", "key": "newdex/0"},
                ],
                "errors": [],
            })
        );
    }

    #[test]
    fn check_says_ok_or_prints_every_violation() {
        let rows = ManifestRows {
            revision: 3,
            ..loadable()
        };
        let good = check(&rows, &every_chain(&rows), false);
        assert_eq!(good.exit, Exit::Done, "{:?}", good.err);
        assert!(
            good.out[0].starts_with("ok: revision 3, "),
            "{:?}",
            good.out
        );
        assert!(good.out[0].ends_with(" venues"), "{:?}", good.out);
        assert!(good.err.is_empty());

        let bad = check(&rows, &chains(&[]), false);
        assert_eq!(bad.exit, Exit::Refused);
        assert!(bad.out.is_empty());
        let (last, violations) = bad.err.split_last().expect("lines");
        assert_eq!(last, "refused: the node would not load this manifest");
        let expected = match validate(&rows, &chains(&[])) {
            Err(violations) => refusal_lines(&violations),
            Ok(_) => panic!("refused"),
        };
        assert_eq!(violations, expected.as_slice());

        let json = check(&rows, &chains(&[]), true);
        assert_eq!(json.exit, Exit::Refused);
        let object: Value = serde_json::from_str(&json.out[0]).expect("json");
        assert_eq!(object["errors"], json!(expected));
    }

    #[test]
    fn log_prints_one_line_per_record_and_its_note() {
        let changes = [
            ChangeEntry {
                id: 9,
                at: "2026-12-17T09:30:00Z".to_owned(),
                command: "set-active".to_owned(),
                table: "market".to_owned(),
                key: "kraken-eth-usd".to_owned(),
                kind: "changed",
                note: Some("paused for the upgrade".to_owned()),
            },
            ChangeEntry {
                id: 8,
                at: "2026-12-17T09:00:00Z".to_owned(),
                command: "add-market".to_owned(),
                table: "market".to_owned(),
                key: "kraken-eth-usd".to_owned(),
                kind: "added",
                note: None,
            },
        ];
        assert_eq!(
            log(&changes, false).out,
            [
                "9 2026-12-17T09:30:00Z set-active market kraken-eth-usd changed paused for the upgrade",
                "8 2026-12-17T09:00:00Z add-market market kraken-eth-usd added",
            ]
        );
        let object: Value = serde_json::from_str(&log(&changes, true).out[0]).expect("json");
        assert_eq!(object["revision"], 9);
        assert_eq!(object["changes"][1]["change"], "added");
        assert_eq!(object["changes"][1]["note"], Value::Null);
        let empty: Value = serde_json::from_str(&log(&[], true).out[0]).expect("json");
        assert_eq!(empty["revision"], 0);
        assert!(log(&[], false).out.is_empty());
    }
}
