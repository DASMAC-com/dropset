//! The manifest's rows as the database holds them, unchecked: what the
//! one validation function is handed (`docs/node/manifest.md`, "The manifest
//! rows"). Text is text and numbers stay signed, so a row a test writes
//! with any value is reported by the rule it breaks, never refused here.

use std::collections::BTreeMap;

use crate::model::UnixMicros;

/// Every row of one revision. The order of rows in each list means
/// nothing; the revision is passed through and no rule judges it.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ManifestRows {
    pub revision: u64,
    pub assets: Vec<AssetRow>,
    pub chains: Vec<ChainRow>,
    pub tokens: Vec<TokenRow>,
    pub venues: Vec<VenueRow>,
    pub markets: Vec<MarketRow>,
    pub fees: Vec<FeeRow>,
    pub retention: Vec<RetentionRow>,
}

/// A `manifest_asset` row.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AssetRow {
    pub symbol: String,
}

/// A `manifest_chain` row.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ChainRow {
    pub name: String,
    pub kind: String,
    pub chain_id: Option<i64>,
    pub confirmations: i32,
    pub undo_depth: i32,
    pub poll_secs: Option<i32>,
    pub data_fee: String,
    pub gas_asset: String,
}

/// A `manifest_token` row.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TokenRow {
    pub asset: String,
    pub chain: String,
    pub address: String,
    pub decimals: i16,
}

/// A `manifest_venue` row. `contracts`, a JSON object in the database, is
/// name to address text. The reader turns an entry whose value is not text
/// into its JSON type, a space and its JSON (`number 7`), which `V2` then
/// refuses.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct VenueRow {
    pub name: String,
    pub exchange: String,
    pub chain: Option<String>,
    pub contracts: BTreeMap<String, String>,
    pub depth: Option<i32>,
    pub reconcile_secs: Option<i32>,
    pub active: bool,
}

/// A `manifest_market` row.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MarketRow {
    pub id: String,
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

/// A `manifest_fee` row. Alone of the rows it keeps its `created_at`: a
/// hand fee's `observed` is when it was set.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FeeRow {
    pub venue: String,
    pub market: Option<String>,
    pub taker_ppb: i32,
    pub created_at: UnixMicros,
}

/// A `manifest_retention` row.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RetentionRow {
    pub venue: Option<String>,
    pub after_days: i32,
    pub keep: String,
    pub cuts_every_secs: Option<i32>,
}

impl TokenRow {
    /// The violation key: `EURC@base`.
    pub fn key(&self) -> String {
        format!("{}@{}", self.asset, self.chain)
    }
}

impl FeeRow {
    /// The violation key: its market, or its venue when it has none.
    pub fn key(&self) -> String {
        self.market.clone().unwrap_or_else(|| self.venue.clone())
    }
}

impl RetentionRow {
    /// The violation key: `kraken/7`, or `*/7` with no venue.
    pub fn key(&self) -> String {
        format!(
            "{}/{}",
            self.venue.as_deref().unwrap_or("*"),
            self.after_days
        )
    }
}
