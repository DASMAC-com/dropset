//! A manifest row as its columns: the key validation spells it by, and
//! each column by name with its value as JSON, in the table's column
//! order, an unset column as `null`. `manifest list` prints it, and the
//! change record's `before` and `after` are the same object.

use serde_json::{Map, Value};

use crate::manifest::rows::{ManifestRows, Row};
use crate::manifest::Table;

/// One row of one table.
#[derive(Clone, Debug, PartialEq)]
pub struct Entry {
    pub key: String,
    pub columns: Vec<(&'static str, Value)>,
    /// A venue or market that is switched off.
    pub off: bool,
}

impl Entry {
    /// The columns as one JSON object keyed by column name.
    pub fn object(&self) -> Value {
        let map: Map<String, Value> = self
            .columns
            .iter()
            .map(|(name, value)| ((*name).to_owned(), value.clone()))
            .collect();
        Value::Object(map)
    }

    /// The `list` line: the key, then `column=value` for every column that
    /// is set but `active`, which is the last word `off` when false.
    pub fn line(&self) -> String {
        let mut words = vec![self.key.clone()];
        for (name, value) in &self.columns {
            if *name == "active" {
                continue;
            }
            match value {
                Value::Null => {}
                Value::String(text) => words.push(format!("{name}={text}")),
                other => words.push(format!("{name}={other}")),
            }
        }
        if self.off {
            words.push("off".to_owned());
        }
        words.join(" ")
    }
}

/// The table's rows in the read's order, which is key order.
pub fn entries(rows: &ManifestRows, table: Table) -> Vec<Entry> {
    rows.of(table).into_iter().map(entry).collect()
}

/// One row's columns. A fee's `created_at` is left out, as the change
/// record leaves it out.
pub fn entry(row: Row<'_>) -> Entry {
    let key = row.key();
    let (columns, off) = match row {
        Row::Asset(r) => (vec![("symbol", text(&r.symbol))], false),
        Row::Chain(r) => (
            vec![
                ("name", text(&r.name)),
                ("kind", text(&r.kind)),
                ("chain_id", Value::from(r.chain_id)),
                ("confirmations", Value::from(r.confirmations)),
                ("undo_depth", Value::from(r.undo_depth)),
                ("poll_secs", Value::from(r.poll_secs)),
                ("data_fee", text(&r.data_fee)),
                ("gas_asset", text(&r.gas_asset)),
            ],
            false,
        ),
        Row::Token(r) => (
            vec![
                ("asset", text(&r.asset)),
                ("chain", text(&r.chain)),
                ("address", text(&r.address)),
                ("decimals", Value::from(r.decimals)),
            ],
            false,
        ),
        Row::Venue(r) => {
            let contracts: Map<String, Value> = r
                .contracts
                .iter()
                .map(|(name, address)| (name.clone(), text(address)))
                .collect();
            (
                vec![
                    ("name", text(&r.name)),
                    ("exchange", text(&r.exchange)),
                    ("chain", Value::from(r.chain.clone())),
                    ("contracts", Value::Object(contracts)),
                    ("depth", Value::from(r.depth)),
                    ("reconcile_secs", Value::from(r.reconcile_secs)),
                    ("active", Value::from(r.active)),
                ],
                !r.active,
            )
        }
        Row::Market(r) => (
            vec![
                ("id", text(&r.id)),
                ("venue", text(&r.venue)),
                ("base", text(&r.base)),
                ("quote", text(&r.quote)),
                ("address", Value::from(r.address.clone())),
                ("base_decimals", Value::from(r.base_decimals)),
                ("quote_decimals", Value::from(r.quote_decimals)),
                ("key_fee", Value::from(r.key_fee)),
                ("key_tick_spacing", Value::from(r.key_tick_spacing)),
                ("active", Value::from(r.active)),
            ],
            !r.active,
        ),
        Row::Fee(r) => (
            vec![
                ("venue", text(&r.venue)),
                ("market", Value::from(r.market.clone())),
                ("taker_ppb", Value::from(r.taker_ppb)),
            ],
            false,
        ),
        Row::Retention(r) => (
            vec![
                ("venue", Value::from(r.venue.clone())),
                ("after_days", Value::from(r.after_days)),
                ("keep", text(&r.keep)),
                ("cuts_every_secs", Value::from(r.cuts_every_secs)),
            ],
            false,
        ),
    };
    Entry { key, columns, off }
}

fn text(value: &str) -> Value {
    Value::String(value.to_owned())
}
