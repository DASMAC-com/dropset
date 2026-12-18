//! The one function that decides whether a manifest's rows are valid,
//! what is wrong with them, and the first of validation's two passes: the
//! rules that hold for every row, switched on or not (`docs/node/manifest.md`,
//! "The manifest rows"). No database, no network, no environment, no
//! clock and no log.
//!
//! One mistake gives one line: a row that fails a rule about its own
//! shape is not judged by the rules that build on that shape, and a row
//! that is not sound is no target for a reference, so a row naming it is
//! reported for the reference alone.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use super::rows::{AssetRow, ChainRow, ManifestRows, MarketRow, RetentionRow, VenueRow};
use super::{Address, Manifest, Table};
use crate::model::{
    is_letter_or_digit, is_lower, is_lower_or_digit, shaped, AssetId, ChainName, Exchange,
};

mod build;
mod on;

#[cfg(test)]
pub(crate) mod cases;
#[cfg(test)]
mod tests;
/// Rows that pass every rule of both passes, for a test that needs a
/// manifest that loads.
#[cfg(test)]
pub(crate) use on::tests::rows as loadable;

/// Judges `rows` and builds the manifest of what is switched on.
/// `rpc_chains` names the chains that have an RPC variable, the one fact
/// about the surroundings a rule reads (`V16`). Every violation of both
/// passes is returned, sorted; with none, the manifest. An empty list
/// means rows passed both passes and still did not convert: a rule that
/// should have refused them did not, a fault in this binary, not the rows.
pub fn validate(
    rows: &ManifestRows,
    rpc_chains: &BTreeSet<String>,
) -> Result<Manifest, Vec<Violation>> {
    let mut violations = every_row(rows);
    let second = on::switched_on(rows, rpc_chains, &violations);
    violations.extend(second);
    if violations.is_empty() {
        // Never empty for rows that pass both passes: every conversion
        // the build makes is one a rule guarantees.
        build::build(rows).ok_or_else(Vec::new)
    } else {
        Err(sorted(violations))
    }
}

/// The rule a violation breaks, by its id in the design. The gaps are ids
/// that do not exist; the order is the ids' number order.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Rule {
    V1,
    V2,
    V5,
    V7,
    V8,
    V9,
    V10,
    V11,
    V12,
    V13,
    V14,
    V15,
    V16,
    V24,
    V25,
}

impl Rule {
    pub fn as_str(self) -> &'static str {
        match self {
            Rule::V1 => "V1",
            Rule::V2 => "V2",
            Rule::V5 => "V5",
            Rule::V7 => "V7",
            Rule::V8 => "V8",
            Rule::V9 => "V9",
            Rule::V10 => "V10",
            Rule::V11 => "V11",
            Rule::V12 => "V12",
            Rule::V13 => "V13",
            Rule::V14 => "V14",
            Rule::V15 => "V15",
            Rule::V16 => "V16",
            Rule::V24 => "V24",
            Rule::V25 => "V25",
        }
    }
}

impl fmt::Display for Rule {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// One thing wrong with one row. `key` names the row; `what` may quote
/// the row's values, since the manifest holds no secret and no URL.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Violation {
    pub rule: Rule,
    pub table: Table,
    pub key: String,
    pub what: String,
}

impl fmt::Display for Violation {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "error: {}: {} {}: {}",
            self.rule, self.table, self.key, self.what
        )
    }
}

/// Sorts violations by table, then key, then rule, and drops repeats: two
/// rows with one key break their rules once.
pub(super) fn sorted(mut violations: Vec<Violation>) -> Vec<Violation> {
    violations.sort_by(|a, b| {
        (a.table, &a.key, a.rule, &a.what).cmp(&(b.table, &b.key, b.rule, &b.what))
    });
    violations.dedup();
    violations
}

/// The address texts of `V2`.
const NOT_EVM: &str = "the address is not 0x and 40 hex digits";
const NOT_EVM_WORD: &str = "the address is not 0x and 64 hex digits";
const NOT_SOLANA: &str = "the address is not a Solana address";

/// The first pass: every rule that holds for every row, sorted.
pub(super) fn every_row(rows: &ManifestRows) -> Vec<Violation> {
    let index = Index::new(rows);
    let mut out = Out::default();
    assets(rows, &mut out);
    chains(rows, &index, &mut out);
    tokens(rows, &index, &mut out);
    venues(rows, &index, &mut out);
    markets(rows, &index, &mut out);
    fees(rows, &index, &mut out);
    retention(rows, &index, &mut out);
    sorted(out.0)
}

/// The violations found so far.
#[derive(Default)]
struct Out(Vec<Violation>);

impl Out {
    fn push(&mut self, rule: Rule, table: Table, key: &str, what: impl Into<String>) {
        self.0.push(Violation {
            rule,
            table,
            key: key.to_owned(),
            what: what.into(),
        });
    }
}

/// The sound rows a reference may name, and the rows looked up by key for
/// their columns, which holds only keys that appear once.
struct Index<'a> {
    assets: BTreeSet<&'a str>,
    chains: BTreeSet<&'a str>,
    venues: BTreeSet<&'a str>,
    markets: BTreeSet<&'a str>,
    chain: BTreeMap<&'a str, &'a ChainRow>,
    venue: BTreeMap<&'a str, &'a VenueRow>,
}

impl<'a> Index<'a> {
    fn new(rows: &'a ManifestRows) -> Index<'a> {
        let chain_sound = |c: &ChainRow| name_shape(&c.name);
        Index {
            assets: rows
                .assets
                .iter()
                .filter(|a| symbol_shape(&a.symbol))
                .map(|a| a.symbol.as_str())
                .collect(),
            chains: rows
                .chains
                .iter()
                .filter(|c| chain_sound(c))
                .map(|c| c.name.as_str())
                .collect(),
            venues: rows
                .venues
                .iter()
                .filter(|v| venue_sound(v))
                .map(|v| v.name.as_str())
                .collect(),
            markets: rows
                .markets
                .iter()
                .filter(|m| id_is_derived(m))
                .map(|m| m.id.as_str())
                .collect(),
            chain: unique(&rows.chains, |c| &c.name, chain_sound),
            venue: unique(&rows.venues, |v| &v.name, venue_sound),
        }
    }

    /// The kind of the named chain, when it is sound and appears once.
    fn chain_kind(&self, chain: Option<&str>) -> Option<&'a str> {
        self.chain.get(chain?).map(|c| c.kind.as_str())
    }
}

/// The sound rows by key, leaving out every key that appears twice.
fn unique<'a, T>(
    rows: &'a [T],
    key: impl Fn(&'a T) -> &'a String,
    sound: impl Fn(&T) -> bool,
) -> BTreeMap<&'a str, &'a T> {
    let twice = repeated(rows.iter().map(|row| key(row).as_str()));
    rows.iter()
        .filter(|row| sound(row) && !twice.contains(key(row).as_str()))
        .map(|row| (key(row).as_str(), row))
        .collect()
}

/// The keys that appear more than once.
fn repeated<K: Ord>(keys: impl Iterator<Item = K>) -> BTreeSet<K> {
    let mut seen = BTreeSet::new();
    let mut twice = BTreeSet::new();
    for key in keys {
        if seen.contains(&key) {
            twice.insert(key);
        } else {
            seen.insert(key);
        }
    }
    twice
}

/// For each value shared by rows of different keys, every key after the
/// first in key order, paired with that first key: the later rows are the
/// ones reported.
fn shared(pairs: impl Iterator<Item = (String, String)>) -> Vec<(String, String)> {
    let mut by_value: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    for (value, key) in pairs {
        by_value.entry(value).or_default().insert(key);
    }
    let mut later = Vec::new();
    for keys in by_value.values() {
        let mut keys = keys.iter();
        if let Some(first) = keys.next() {
            later.extend(keys.map(|key| (key.clone(), first.clone())));
        }
    }
    later
}

// Each shape below is the migration's regex. The model's `shaped` counts
// bytes and passes ASCII only, so a passing text's bytes are its
// characters, as the migration's checks count them.

/// `^[A-Za-z][A-Za-z0-9]{1,9}$`, an `AssetId`'s shape.
fn symbol_shape(text: &str) -> bool {
    AssetId::parse(text).is_some()
}

/// `^[a-z][a-z0-9]{1,19}$`, a `ChainName`'s shape: a chain's name and its
/// kind.
fn name_shape(text: &str) -> bool {
    ChainName::parse(text).is_some()
}

/// `^[a-z][a-z0-9_]{1,19}$`
fn data_fee_shape(text: &str) -> bool {
    shaped(text, 2, 20, is_lower, |c| is_lower_or_digit(c) || c == '_')
}

/// `^[a-z]{1,20}$`
fn keep_shape(text: &str) -> bool {
    shaped(text, 1, 20, is_lower, is_lower)
}

/// `^[a-z][a-z0-9]*(-[a-z0-9]+)*$`
fn exchange_shape(text: &str) -> bool {
    let mut parts = text.split('-');
    let first = parts.next().unwrap_or_default();
    shaped(first, 1, usize::MAX, is_lower, is_lower_or_digit)
        && parts.all(|part| shaped(part, 1, usize::MAX, is_lower_or_digit, is_lower_or_digit))
}

/// `^[0-9A-Za-z]{32,66}$`, a pool market id's address part.
fn address_shape(text: &str) -> bool {
    shaped(text, 32, 66, is_letter_or_digit, is_letter_or_digit)
}

/// `address !~ '^0x' OR address = lower(address)`, for text already of
/// the address shape, so ASCII.
fn hex_is_lower(text: &str) -> bool {
    !text.starts_with("0x") || !text.bytes().any(|b| b.is_ascii_uppercase())
}

/// A venue is sound when its exchange has its shape and its name is
/// derived from it: `name = exchange || coalesce('-' || chain, '')`.
fn venue_sound(venue: &VenueRow) -> bool {
    exchange_shape(&venue.exchange) && name_is_derived(venue)
}

fn name_is_derived(venue: &VenueRow) -> bool {
    let derived = match &venue.chain {
        Some(chain) => format!("{}-{chain}", venue.exchange),
        None => venue.exchange.clone(),
    };
    venue.name == derived
}

/// `id = venue || ':' || coalesce(address, base || '-' || quote)`
fn id_is_derived(market: &MarketRow) -> bool {
    let rest = match &market.address {
        Some(address) => address.clone(),
        None => format!("{}-{}", market.base, market.quote),
    };
    market.id == format!("{}:{rest}", market.venue)
}

/// The `V2` text for `text` on a chain of `kind`, a word (64 hex digits)
/// when `word`; `None` when it is spelled right or the kind is one this
/// binary does not know.
fn misspelled(kind: &str, word: bool, text: &str) -> Option<&'static str> {
    let (parsed, what) = match kind {
        "evm" if word => (Address::parse_evm_word(text), NOT_EVM_WORD),
        "evm" => (Address::parse_evm(text), NOT_EVM),
        "solana" => (Address::parse_solana(text), NOT_SOLANA),
        _ => return None,
    };
    parsed.is_none().then_some(what)
}

/// Judges an address column of the address shape: `V1`'s two checks, then
/// `V2` against `kind` when the shape holds. `None` for `kind` skips `V2`.
fn address(out: &mut Out, table: Table, key: &str, text: &str, kind: Option<&str>, word: bool) {
    if !address_shape(text) {
        out.push(
            Rule::V1,
            table,
            key,
            "the address is not 32 to 66 letters and digits",
        );
    } else if !hex_is_lower(text) {
        out.push(Rule::V1, table, key, "a 0x address has a capital");
    } else if let Some(what) = kind.and_then(|kind| misspelled(kind, word, text)) {
        out.push(Rule::V2, table, key, what);
    }
}

fn assets(rows: &ManifestRows, out: &mut Out) {
    let t = Table::Asset;
    for symbol in repeated(rows.assets.iter().map(|a| a.symbol.as_str())) {
        out.push(Rule::V1, t, symbol, "the symbol appears twice");
    }
    for AssetRow { symbol } in &rows.assets {
        if !symbol_shape(symbol) {
            out.push(
                Rule::V1,
                t,
                symbol,
                "not a letter then 1 to 9 letters or digits",
            );
        }
    }
    let sound = rows
        .assets
        .iter()
        .filter(|a| symbol_shape(&a.symbol))
        .map(|a| (a.symbol.to_ascii_lowercase(), a.symbol.clone()));
    for (symbol, first) in shared(sound) {
        out.push(
            Rule::V1,
            t,
            &symbol,
            format!("differs from {first} only by capitals"),
        );
    }
}

fn chains(rows: &ManifestRows, index: &Index<'_>, out: &mut Out) {
    let t = Table::Chain;
    for name in repeated(rows.chains.iter().map(|c| c.name.as_str())) {
        out.push(Rule::V1, t, name, "the name appears twice");
    }
    for c in &rows.chains {
        let mut v1 = |broken: bool, what: String| {
            if broken {
                out.push(Rule::V1, t, &c.name, what);
            }
        };
        v1(
            !name_shape(&c.name),
            "not a lower-case letter then 1 to 19 more or digits".into(),
        );
        v1(
            !name_shape(&c.kind),
            "kind is not a lower-case word of 2 to 20".into(),
        );
        v1(
            c.chain_id.is_some_and(|id| id <= 0),
            "chain_id is not above zero".into(),
        );
        v1(c.confirmations < 0, "confirmations is below zero".into());
        v1(c.undo_depth < 0, "undo_depth is below zero".into());
        v1(
            c.poll_secs.is_some_and(|secs| secs <= 0),
            "poll_secs is not above zero".into(),
        );
        v1(
            !data_fee_shape(&c.data_fee),
            "data_fee is not a lower-case word of 2 to 20".into(),
        );
        v1(
            !index.assets.contains(c.gas_asset.as_str()),
            format!("gas_asset {} is not an asset", c.gas_asset),
        );
    }
}

fn tokens(rows: &ManifestRows, index: &Index<'_>, out: &mut Out) {
    let t = Table::Token;
    for key in repeated(rows.tokens.iter().map(|token| token.key())) {
        out.push(Rule::V1, t, &key, "the asset has two rows on this chain");
    }
    let on_chain = rows
        .tokens
        .iter()
        .map(|token| (format!("{}\n{}", token.chain, token.address), token.key()));
    for (key, first) in shared(on_chain) {
        let asset = first
            .split_once('@')
            .map_or(first.as_str(), |(asset, _)| asset);
        out.push(Rule::V1, t, &key, format!("the address is also {asset}'s"));
    }
    for token in &rows.tokens {
        let key = token.key();
        let kind = index.chain_kind(Some(&token.chain));
        address(out, t, &key, &token.address, kind, false);
        if !(0..=36).contains(&token.decimals) {
            out.push(Rule::V1, t, &key, "decimals is not 0 to 36");
        }
        if !index.assets.contains(token.asset.as_str()) {
            out.push(
                Rule::V1,
                t,
                &key,
                format!("{} is not an asset", token.asset),
            );
        }
        if !index.chains.contains(token.chain.as_str()) {
            out.push(Rule::V1, t, &key, format!("{} is not a chain", token.chain));
        }
    }
}

fn venues(rows: &ManifestRows, index: &Index<'_>, out: &mut Out) {
    let t = Table::Venue;
    for name in repeated(rows.venues.iter().map(|v| v.name.as_str())) {
        out.push(Rule::V1, t, name, "the name appears twice");
    }
    for v in &rows.venues {
        let key = v.name.as_str();
        if !exchange_shape(&v.exchange) {
            out.push(
                Rule::V1,
                t,
                key,
                "exchange is not lower-case words and hyphens",
            );
        } else if !name_is_derived(v) {
            out.push(Rule::V1, t, key, "the name is not its exchange and chain");
        }
        match &v.chain {
            Some(chain) if !index.chains.contains(chain.as_str()) => {
                out.push(Rule::V1, t, key, format!("{chain} is not a chain"));
            }
            Some(_) => {
                if let Some(kind) = index.chain_kind(v.chain.as_deref()) {
                    for (name, text) in &v.contracts {
                        if let Some(what) = misspelled(kind, false, text) {
                            out.push(Rule::V2, t, key, format!("contract {name}: {what}"));
                        }
                    }
                }
            }
            None if !v.contracts.is_empty() => {
                out.push(Rule::V1, t, key, "contracts on a venue with no chain");
            }
            None => {}
        }
        if v.depth.is_some_and(|depth| depth <= 0) {
            out.push(Rule::V1, t, key, "depth is not above zero");
        }
        if v.reconcile_secs.is_some_and(|secs| secs <= 0) {
            out.push(Rule::V1, t, key, "reconcile_secs is not above zero");
        }
    }
}

fn markets(rows: &ManifestRows, index: &Index<'_>, out: &mut Out) {
    let t = Table::Market;
    for id in repeated(rows.markets.iter().map(|m| m.id.as_str())) {
        out.push(Rule::V1, t, id, "the id appears twice");
    }
    for m in &rows.markets {
        let key = m.id.as_str();
        let mut v1 = |broken: bool, what: String| {
            if broken {
                out.push(Rule::V1, t, key, what);
            }
        };
        v1(
            !index.venues.contains(m.venue.as_str()),
            format!("{} is not a venue", m.venue),
        );
        for asset in [&m.base, &m.quote] {
            v1(
                !index.assets.contains(asset.as_str()),
                format!("{asset} is not an asset"),
            );
        }
        v1(
            !id_is_derived(m),
            "the id is not its venue and pair, or address".into(),
        );
        v1(m.base == m.quote, "base and quote are the same".into());
        v1(
            m.base_decimals.is_some() != m.quote_decimals.is_some(),
            "one of the two decimals is unset".into(),
        );
        for (column, decimals) in [
            ("base_decimals", m.base_decimals),
            ("quote_decimals", m.quote_decimals),
        ] {
            v1(
                decimals.is_some_and(|d| !(0..=36).contains(&d)),
                format!("{column} is not 0 to 36"),
            );
        }
        v1(
            m.key_fee.is_some() != m.key_tick_spacing.is_some(),
            "one of the two key columns is unset".into(),
        );
        v1(
            m.key_fee.is_some_and(|fee| fee < 0),
            "key_fee is below zero".into(),
        );
        v1(
            m.key_tick_spacing.is_some_and(|spacing| spacing <= 0),
            "key_tick_spacing is not above zero".into(),
        );
        if let Some(text) = &m.address {
            let venue = index.venue.get(m.venue.as_str());
            let exchange = venue.and_then(|v| Exchange::from_name(&v.exchange));
            let kind = venue
                .zip(exchange)
                .and_then(|(v, _)| index.chain_kind(v.chain.as_deref()));
            let word = exchange == Some(Exchange::UniswapV4);
            address(out, t, key, text, kind, word);
        }
    }
}

fn fees(rows: &ManifestRows, index: &Index<'_>, out: &mut Out) {
    let t = Table::Fee;
    let scopes = repeated(
        rows.fees
            .iter()
            .map(|f| (f.venue.as_str(), f.market.as_deref())),
    );
    for fee in &rows.fees {
        let key = fee.key();
        let venue_known = index.venues.contains(fee.venue.as_str());
        if !venue_known {
            out.push(Rule::V1, t, &key, format!("{} is not a venue", fee.venue));
        }
        if let Some(market) = &fee.market {
            if !index.markets.contains(market.as_str()) {
                out.push(Rule::V1, t, &key, format!("{market} is not a market"));
            } else if venue_known && !market.starts_with(&format!("{}:", fee.venue)) {
                out.push(Rule::V1, t, &key, "the market is not on this venue");
            }
        }
        if scopes.contains(&(fee.venue.as_str(), fee.market.as_deref())) {
            out.push(Rule::V1, t, &key, "a second fee row for the same scope");
        }
        if !(0..=1_000_000_000).contains(&fee.taker_ppb) {
            out.push(Rule::V1, t, &key, "taker_ppb is not 0 to 1000000000");
        }
        let venue = index.venue.get(fee.venue.as_str());
        if venue.is_some_and(|v| v.chain.is_some()) {
            out.push(
                Rule::V5,
                t,
                &key,
                "the venue has a chain; a pool's fee is read from the pool",
            );
        }
    }
}

/// How much a retention rule keeps, most first: `all`, `cuts` with no
/// interval, `cuts` at an interval (smaller first), `none`.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Kept {
    All,
    Cuts,
    CutsEvery(i32),
    Nothing,
}

/// What a row keeps, when every part of it that says so is sound.
fn kept(row: &RetentionRow) -> Option<Kept> {
    match (row.keep.as_str(), row.cuts_every_secs) {
        ("all", None) => Some(Kept::All),
        ("cuts", None) => Some(Kept::Cuts),
        ("cuts", Some(secs)) if secs > 0 => Some(Kept::CutsEvery(secs)),
        ("none", None) => Some(Kept::Nothing),
        _ => None,
    }
}

fn retention(rows: &ManifestRows, index: &Index<'_>, out: &mut Out) {
    let t = Table::Retention;
    let ages = repeated(
        rows.retention
            .iter()
            .map(|r| (r.venue.as_deref(), r.after_days)),
    );
    // The rows `V8` orders, by venue, then age.
    let mut ladders: BTreeMap<Option<&str>, Vec<(i32, Kept, String)>> = BTreeMap::new();
    for r in &rows.retention {
        let key = r.key();
        let mut push = |rule: Rule, broken: bool, what: String| {
            if broken {
                out.push(rule, t, &key, what);
            }
        };
        if let Some(venue) = &r.venue {
            let known = index.venues.contains(venue.as_str());
            push(Rule::V1, !known, format!("{venue} is not a venue"));
            let chained = index
                .venue
                .get(venue.as_str())
                .is_some_and(|v| v.chain.is_some());
            push(Rule::V7, chained, "the venue has a chain".into());
        }
        let twice = ages.contains(&(r.venue.as_deref(), r.after_days));
        push(Rule::V1, twice, "a second rule for the same age".into());
        let shaped = keep_shape(&r.keep);
        push(
            Rule::V1,
            !shaped,
            "keep is not a lower-case word of 1 to 20".into(),
        );
        push(
            Rule::V1,
            r.after_days < 0,
            "after_days is below zero".into(),
        );
        push(
            Rule::V1,
            r.cuts_every_secs.is_some_and(|secs| secs <= 0),
            "cuts_every_secs is not above zero".into(),
        );
        let known = matches!(r.keep.as_str(), "all" | "cuts" | "none");
        push(
            Rule::V7,
            shaped && !known,
            format!("keep {} is not a word this binary knows", r.keep),
        );
        push(
            Rule::V7,
            known && r.keep != "cuts" && r.cuts_every_secs.is_some_and(|secs| secs > 0),
            "cuts_every_secs is set and keep is not cuts".into(),
        );
        if let Some(kept) = kept(r).filter(|_| !twice && r.after_days >= 0) {
            ladders
                .entry(r.venue.as_deref())
                .or_default()
                .push((r.after_days, kept, key.clone()));
        }
    }
    for ladder in ladders.values_mut() {
        ladder.sort();
        for pair in ladder.windows(2) {
            if let [(days, before, _), (_, after, key)] = pair {
                if after < before {
                    out.push(
                        Rule::V8,
                        t,
                        key,
                        format!("keeps more than the rule at {days} days"),
                    );
                }
            }
        }
    }
}
