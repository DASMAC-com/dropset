//! A new manifest row built from its values, wherever they were read: the
//! adding commands take them from flags. What a row derives is made here:
//! a venue's name, a market's id, the lower case of a hex address and the
//! columns' defaults. No value is judged here; that is validation's, which
//! derives the name and the id again to check them.

use std::collections::BTreeMap;

use super::change::word;
use crate::manifest::columns::entry;
use crate::manifest::rows::{AssetRow, ChainRow, ManifestRows, MarketRow, Row, TokenRow, VenueRow};

/// A row of one of the five tables the adding commands add to.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum NewRow {
    Asset(AssetRow),
    Chain(ChainRow),
    Token(TokenRow),
    Venue(VenueRow),
    Market(MarketRow),
}

impl NewRow {
    pub fn row(&self) -> Row<'_> {
        match self {
            NewRow::Asset(r) => Row::Asset(r),
            NewRow::Chain(r) => Row::Chain(r),
            NewRow::Token(r) => Row::Token(r),
            NewRow::Venue(r) => Row::Venue(r),
            NewRow::Market(r) => Row::Market(r),
        }
    }
}

/// An asset's values.
#[derive(Clone, Debug)]
pub struct AssetValues {
    pub symbol: String,
}

/// A chain's values; an unset one takes its column's default.
#[derive(Clone, Debug)]
pub struct ChainValues {
    pub name: String,
    pub kind: String,
    pub chain_id: Option<i64>,
    pub confirmations: Option<i32>,
    pub undo_depth: i32,
    pub poll_secs: Option<i32>,
    pub data_fee: Option<String>,
    pub gas_asset: String,
}

/// A token's values.
#[derive(Clone, Debug)]
pub struct TokenValues {
    pub asset: String,
    pub chain: String,
    pub address: String,
    pub decimals: i16,
}

/// A venue's values; its name is derived.
#[derive(Clone, Debug)]
pub struct VenueValues {
    pub exchange: String,
    pub chain: Option<String>,
    pub contracts: BTreeMap<String, String>,
    pub depth: Option<i32>,
    pub reconcile_secs: Option<i32>,
    pub active: bool,
}

/// A market's values; its id is derived. A pair given by half is refused
/// by validation.
#[derive(Clone, Debug)]
pub struct MarketValues {
    pub venue: String,
    pub base: String,
    pub quote: String,
    pub address: Option<String>,
    pub base_decimals: Option<i16>,
    pub quote_decimals: Option<i16>,
    pub key_fee: Option<i32>,
    pub key_tick_spacing: Option<i32>,
    pub active: bool,
}

impl From<AssetValues> for NewRow {
    fn from(values: AssetValues) -> NewRow {
        NewRow::Asset(AssetRow {
            symbol: values.symbol,
        })
    }
}

impl From<ChainValues> for NewRow {
    fn from(values: ChainValues) -> NewRow {
        NewRow::Chain(ChainRow {
            name: values.name,
            kind: values.kind,
            chain_id: values.chain_id,
            confirmations: values.confirmations.unwrap_or(0),
            undo_depth: values.undo_depth,
            poll_secs: values.poll_secs,
            data_fee: values.data_fee.unwrap_or_else(|| "none".to_owned()),
            gas_asset: values.gas_asset,
        })
    }
}

impl From<TokenValues> for NewRow {
    fn from(values: TokenValues) -> NewRow {
        NewRow::Token(TokenRow {
            asset: values.asset,
            chain: values.chain,
            address: stored(values.address),
            decimals: values.decimals,
        })
    }
}

impl From<VenueValues> for NewRow {
    fn from(values: VenueValues) -> NewRow {
        let name = match &values.chain {
            None => values.exchange.clone(),
            Some(chain) => format!("{}-{chain}", values.exchange),
        };
        NewRow::Venue(VenueRow {
            name,
            exchange: values.exchange,
            chain: values.chain,
            contracts: values
                .contracts
                .into_iter()
                .map(|(name, address)| (name, stored(address)))
                .collect(),
            depth: values.depth,
            reconcile_secs: values.reconcile_secs,
            active: values.active,
        })
    }
}

impl From<MarketValues> for NewRow {
    fn from(values: MarketValues) -> NewRow {
        let address = values.address.map(stored);
        let id = match &address {
            Some(address) => format!("{}:{address}", values.venue),
            None => format!("{}:{}-{}", values.venue, values.base, values.quote),
        };
        NewRow::Market(MarketRow {
            id,
            venue: values.venue,
            base: values.base,
            quote: values.quote,
            address,
            base_decimals: values.base_decimals,
            quote_decimals: values.quote_decimals,
            key_fee: values.key_fee,
            key_tick_spacing: values.key_tick_spacing,
            active: values.active,
        })
    }
}

/// An address as it is stored: a hex one in lower case, any other as given.
fn stored(address: String) -> String {
    if address.starts_with("0x") {
        address.to_ascii_lowercase()
    } else {
        address
    }
}

/// What became of a new row.
#[derive(Debug, PartialEq, Eq)]
pub enum Placed {
    /// No row had its key; it is among the rows now.
    Added,
    /// The same row is there already.
    Same,
    /// A row with its key is there and differs: one line per column. The
    /// rows are unchanged.
    Differs(Vec<String>),
}

/// Puts a new row among the rows, unless its key is taken.
pub fn place(rows: &mut ManifestRows, new: NewRow) -> Placed {
    let (table, key) = (new.row().table(), new.row().key());
    let taken = rows.of(table).into_iter().find(|row| row.key() == key);
    if let Some(held) = taken {
        let (held, wanted) = (entry(held), entry(new.row()));
        let differs: Vec<String> = held
            .columns
            .iter()
            .zip(&wanted.columns)
            .filter(|((_, is), (_, not))| is != not)
            .map(|((name, is), (_, not))| {
                format!(
                    "error: {table} {key}: already there with {name} {}, not {}",
                    word(is),
                    word(not)
                )
            })
            .collect();
        return if differs.is_empty() {
            Placed::Same
        } else {
            Placed::Differs(differs)
        };
    }
    match new {
        NewRow::Asset(r) => rows.assets.push(r),
        NewRow::Chain(r) => rows.chains.push(r),
        NewRow::Token(r) => rows.tokens.push(r),
        NewRow::Venue(r) => rows.venues.push(r),
        NewRow::Market(r) => rows.markets.push(r),
    }
    Placed::Added
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::manifest::loadable;

    #[test]
    fn a_taken_key_names_each_column_that_differs() {
        let mut rows = loadable();
        let before = rows.clone();
        let mut chain = before.chains[0].clone();
        chain.undo_depth += 1;
        chain.poll_secs = Some(9);
        let (key, depth) = (chain.name.clone(), before.chains[0].undo_depth);
        assert_eq!(
            place(&mut rows, NewRow::Chain(chain)),
            Placed::Differs(vec![
                format!(
                    "error: chain {key}: already there with undo_depth {depth}, not {}",
                    depth + 1
                ),
                format!("error: chain {key}: already there with poll_secs null, not 9"),
            ])
        );
        assert_eq!(rows, before);

        let new = NewRow::from(AssetValues {
            symbol: "ZZZ".to_owned(),
        });
        assert_eq!(place(&mut rows, new.clone()), Placed::Added);
        assert_eq!(rows.assets.len(), before.assets.len() + 1);
        assert_eq!(place(&mut rows, new), Placed::Same);
    }
}
