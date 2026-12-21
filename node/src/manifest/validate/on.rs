//! The second pass: the rules that hold only for what is switched on
//! (`docs/node/manifest.md`, "The manifest rows"). A market is on when it and its
//! venue are active; a venue or a chain is judged, and a token read, when a
//! market that is on leads to it, so an older binary starts beside a row
//! naming an exchange, a kind or a word it does not know, as long as that
//! row is off.
//!
//! A row the every-row pass reported is not judged here, and neither is a
//! rule that builds on a row that failed: a market is judged only on a
//! venue whose exchange, chain and kind are known and fit.

use std::collections::{BTreeMap, BTreeSet};

use super::{unique, Out, Rule, Violation};
use crate::manifest::rows::{ChainRow, ManifestRows, MarketRow, TokenRow, VenueRow};
use crate::manifest::{Address, ChainKind, DataFee, Table};
use crate::model::Exchange;

/// The contracts each exchange's adapter is given, by name. An adapter's
/// design changes its own line.
fn contract_names(exchange: Exchange) -> &'static [&'static str] {
    match exchange {
        Exchange::Kraken | Exchange::Coinbase => &[],
        // The Whirlpool program every pool of the venue must be owned by.
        Exchange::Orca => &["program"],
        Exchange::UniswapV3 => &["factory", "quoter", "tick_lens"],
        Exchange::UniswapV4 => &["pool_manager", "state_view", "quoter"],
        Exchange::Aerodrome => &["factory", "quoter"],
    }
}

/// The kind of chain an exchange's venue is on, or `None` when it takes
/// no chain.
fn needs(exchange: Exchange) -> Option<ChainKind> {
    match exchange {
        Exchange::Orca => Some(ChainKind::Solana),
        Exchange::UniswapV3 | Exchange::UniswapV4 | Exchange::Aerodrome => Some(ChainKind::Evm),
        Exchange::Kraken | Exchange::Coinbase => None,
    }
}

/// The book depths Kraken offers.
const KRAKEN_DEPTHS: [i32; 5] = [10, 25, 100, 500, 1000];

/// The highest Uniswap v4 fee, in millionths: `MAX_LP_FEE` in v4-core's
/// `LPFeeLibrary.sol`.
const MAX_V4_FEE: i32 = 1_000_000;

/// The widest Uniswap v4 tick spacing: `MAX_TICK_SPACING` in v4-core's
/// `TickMath.sol`.
const MAX_V4_TICK_SPACING: i32 = 32_767;

pub(super) fn chain_kind(text: &str) -> Option<ChainKind> {
    match text {
        "evm" => Some(ChainKind::Evm),
        "solana" => Some(ChainKind::Solana),
        _ => None,
    }
}

pub(super) fn data_fee(text: &str) -> Option<DataFee> {
    match text {
        "none" => Some(DataFee::None),
        "op_stack" => Some(DataFee::OpStack),
        _ => None,
    }
}

/// An address on a chain of `kind`, a 32-byte word when `word`.
pub(super) fn parse_address(kind: ChainKind, word: bool, text: &str) -> Option<Address> {
    match kind {
        ChainKind::Evm if word => Address::parse_evm_word(text),
        ChainKind::Evm => Address::parse_evm(text),
        ChainKind::Solana => Address::parse_solana(text),
    }
}

/// The rows looked up by key: each chain and venue whose key appears
/// once, and every token by its asset and chain. A repeated token is still
/// found, so a market naming it is not also told it has none; the first
/// pass reported it, and nothing builds on it.
pub(super) struct Lookup<'a> {
    pub(super) chains: BTreeMap<&'a str, &'a ChainRow>,
    pub(super) venues: BTreeMap<&'a str, &'a VenueRow>,
    tokens: BTreeMap<(&'a str, &'a str), &'a TokenRow>,
}

impl<'a> Lookup<'a> {
    pub(super) fn new(rows: &'a ManifestRows) -> Lookup<'a> {
        Lookup {
            chains: unique(&rows.chains, |c| &c.name, |_| true),
            venues: unique(&rows.venues, |v| &v.name, |_| true),
            tokens: rows
                .tokens
                .iter()
                .map(|t| ((t.asset.as_str(), t.chain.as_str()), t))
                .collect(),
        }
    }

    /// The markets that are on, in the rows' order.
    pub(super) fn on_markets(
        &self,
        rows: &'a ManifestRows,
    ) -> impl Iterator<Item = (&'a MarketRow, &'a VenueRow)> + use<'a, '_> {
        rows.markets.iter().filter(|m| m.active).filter_map(|m| {
            let venue = *self.venues.get(m.venue.as_str())?;
            venue.active.then_some((m, venue))
        })
    }

    pub(super) fn token(&self, asset: &str, chain: &str) -> Option<&'a TokenRow> {
        self.tokens.get(&(asset, chain)).copied()
    }

    /// Whether the venue's row names an exchange this binary knows.
    pub(super) fn known(&self, venue: &str) -> bool {
        self.venues
            .get(venue)
            .is_some_and(|v| Exchange::from_name(&v.exchange).is_some())
    }
}

/// The rows the first pass reported, by table and key.
struct Reported<'a>(BTreeSet<(Table, &'a str)>);

impl Reported<'_> {
    fn judged(&self, table: Table, key: &str) -> bool {
        !self.0.contains(&(table, key))
    }
}

/// A venue a market is judged on: its exchange, and on a pool its chain
/// and the chain's kind.
#[derive(Clone, Copy)]
struct Fit<'a> {
    exchange: Exchange,
    chain: Option<(&'a str, ChainKind)>,
}

/// The second pass's violations, unsorted: `first` is the every-row
/// pass's, whose rows are not judged again.
pub(super) fn switched_on(
    rows: &ManifestRows,
    rpc_chains: &BTreeSet<String>,
    first: &[Violation],
) -> Vec<Violation> {
    let reported = Reported(first.iter().map(|v| (v.table, v.key.as_str())).collect());
    let look = Lookup::new(rows);
    let mut out = Out::default();
    let on: Vec<(&MarketRow, &VenueRow)> = look.on_markets(rows).collect();
    let venues: BTreeMap<&str, &VenueRow> = on.iter().map(|(_, v)| (v.name.as_str(), *v)).collect();
    // A chain's own rules build on no venue, so a chain is judged when a
    // venue that is on names it, whether or not that venue was reported.
    let chain_of = |v: &VenueRow| {
        v.chain
            .as_deref()
            .and_then(|name| look.chains.get(name).copied())
            .filter(|c| reported.judged(Table::Chain, &c.name))
    };
    let chains: BTreeMap<&str, &ChainRow> = venues
        .values()
        .filter_map(|v| chain_of(v))
        .map(|c| (c.name.as_str(), c))
        .collect();
    let mut fits: BTreeMap<&str, Fit<'_>> = BTreeMap::new();
    for v in venues
        .values()
        .filter(|v| reported.judged(Table::Venue, &v.name))
    {
        let chain = chain_of(v);
        let kind = chain.and_then(|c| Some((c.name.as_str(), chain_kind(&c.kind)?)));
        if let Some(fit) = venue(&mut out, v, kind) {
            fits.insert(v.name.as_str(), fit);
        }
    }
    for c in chains.values() {
        chain(&mut out, c, rpc_chains);
    }
    for (m, _) in on {
        let fit = fits.get(m.venue.as_str());
        if let Some(fit) = fit.filter(|_| reported.judged(Table::Market, &m.id)) {
            market(&mut out, m, *fit, &look, &reported);
        }
    }
    out.0
}

/// `V9`, `V11`, `V14` and `V15`. The venue's fit when its exchange is
/// known and fits its chain, whose kind is `kind` when it is known.
fn venue<'a>(out: &mut Out, v: &VenueRow, kind: Option<(&'a str, ChainKind)>) -> Option<Fit<'a>> {
    let (t, key) = (Table::Venue, v.name.as_str());
    let Some(exchange) = Exchange::from_name(&v.exchange) else {
        let what = format!("exchange {} is not one this binary knows", v.exchange);
        out.push(Rule::V9, t, key, what);
        return None;
    };
    let names = contract_names(exchange);
    for name in names
        .iter()
        .filter(|name| !v.contracts.contains_key(**name))
    {
        out.push(Rule::V14, t, key, format!("contract {name} is missing"));
    }
    for name in v
        .contracts
        .keys()
        .filter(|name| !names.contains(&name.as_str()))
    {
        let what = format!("contract {name} is not one this exchange uses");
        out.push(Rule::V14, t, key, what);
    }
    match v.depth {
        Some(_) if exchange != Exchange::Kraken => {
            out.push(Rule::V15, t, key, "depth is for kraken only");
        }
        Some(depth) if !KRAKEN_DEPTHS.contains(&depth) => {
            let what = format!("depth {depth} is not one kraken offers");
            out.push(Rule::V15, t, key, what);
        }
        _ => {}
    }
    if v.reconcile_secs.is_some() && needs(exchange).is_none() {
        out.push(Rule::V15, t, key, "reconcile_secs is for pools only");
    }
    let need = |kind: ChainKind| match kind {
        ChainKind::Evm => format!("{exchange} needs an evm chain"),
        ChainKind::Solana => format!("{exchange} needs a solana chain"),
    };
    match (needs(exchange), &v.chain, kind) {
        (None, None, _) => Some(Fit {
            exchange,
            chain: None,
        }),
        (None, Some(_), _) => {
            out.push(Rule::V11, t, key, format!("{exchange} takes no chain"));
            None
        }
        (Some(wanted), None, _) => {
            out.push(Rule::V11, t, key, need(wanted));
            None
        }
        (Some(wanted), Some(_), Some((_, kind))) if kind != wanted => {
            out.push(Rule::V11, t, key, need(wanted));
            None
        }
        // A chain whose kind is not known, or was reported, is no fit to
        // judge: its own row says why.
        (Some(_), Some(_), None) => None,
        (Some(_), Some(_), chain) => Some(Fit { exchange, chain }),
    }
}

/// `V10`, `V24`, `V25` and `V16`.
fn chain(out: &mut Out, c: &ChainRow, rpc_chains: &BTreeSet<String>) {
    let (t, key) = (Table::Chain, c.name.as_str());
    let kind = chain_kind(&c.kind);
    match kind {
        None => {
            let what = format!("kind {} is not one this binary knows", c.kind);
            out.push(Rule::V10, t, key, what);
        }
        Some(ChainKind::Evm) if c.chain_id.is_none() => {
            out.push(Rule::V10, t, key, "an evm chain states no chain_id");
        }
        Some(ChainKind::Solana) if c.chain_id.is_some() => {
            out.push(Rule::V10, t, key, "a solana chain states a chain_id");
        }
        Some(_) => {}
    }
    let solana = kind == Some(ChainKind::Solana);
    match data_fee(&c.data_fee) {
        None => {
            let what = format!("data_fee {} is not a word this binary knows", c.data_fee);
            out.push(Rule::V24, t, key, what);
        }
        Some(DataFee::OpStack) if solana => {
            out.push(Rule::V24, t, key, "a solana chain states a data_fee");
        }
        Some(_) => {}
    }
    if solana && c.poll_secs.is_some() {
        out.push(Rule::V25, t, key, "a solana chain states poll_secs");
    }
    if !rpc_chains.contains(&c.name) {
        let what = "the chain is in use and has no RPC variable";
        out.push(Rule::V16, t, key, what);
    }
}

/// `V12` and `V13`, for a market on a venue that fits.
fn market(out: &mut Out, m: &MarketRow, fit: Fit<'_>, look: &Lookup<'_>, reported: &Reported<'_>) {
    let (t, key) = (Table::Market, m.id.as_str());
    let decimals = m.base_decimals.is_some() || m.quote_decimals.is_some();
    // The two token rows, when both are there and sound.
    let mut tokens = None;
    match fit.chain {
        Some((chain, _)) => {
            if m.address.is_none() {
                out.push(Rule::V12, t, key, "a pool market has no address");
            }
            if decimals {
                out.push(Rule::V12, t, key, "a pool market states decimals");
            }
            let found = [&m.base, &m.quote].map(|asset| (asset, look.token(asset, chain)));
            for (asset, token) in found {
                if token.is_none() {
                    let what = format!("no token row for {asset} on this chain");
                    out.push(Rule::V12, t, key, what);
                }
            }
            if let [(_, Some(base)), (_, Some(quote))] = found {
                let sound = |token: &TokenRow| reported.judged(Table::Token, &token.key());
                tokens = (sound(base) && sound(quote)).then_some((base, quote));
            }
        }
        None => {
            if m.address.is_some() {
                out.push(Rule::V12, t, key, "an exchange market has an address");
            }
            if !decimals {
                out.push(Rule::V12, t, key, "an exchange market states no decimals");
            }
        }
    }
    let key_set = m.key_fee.is_some() || m.key_tick_spacing.is_some();
    if fit.exchange != Exchange::UniswapV4 {
        if key_set {
            out.push(Rule::V13, t, key, "a key is for uniswap-v4 only");
        }
        return;
    }
    let (Some(fee), Some(spacing)) = (m.key_fee, m.key_tick_spacing) else {
        out.push(Rule::V13, t, key, "a uniswap-v4 market states no key");
        return;
    };
    // The limits first: the pool id is hashed from whatever it is given,
    // so a key outside them would name a pool no chain can hold.
    let mut within = true;
    if fee > MAX_V4_FEE {
        out.push(Rule::V13, t, key, "key_fee is above 1000000");
        within = false;
    }
    if spacing > MAX_V4_TICK_SPACING {
        out.push(Rule::V13, t, key, "key_tick_spacing is above 32767");
        within = false;
    }
    let computed = tokens
        .filter(|_| within)
        .and_then(|(base, quote)| pool_id(base, quote, fee, spacing));
    let stated = m.address.as_deref().and_then(Address::parse_evm_word);
    if let Some((computed, stated)) = computed.zip(stated) {
        if computed != stated {
            let what = format!("the address is not the pool id of this key, which is {computed}");
            out.push(Rule::V13, t, key, what);
        }
    }
}

/// The id of the hookless Uniswap v4 pool of two EVM token rows.
fn pool_id(base: &TokenRow, quote: &TokenRow, fee: i32, spacing: i32) -> Option<Address> {
    let bytes = |token: &TokenRow| match Address::parse_evm(&token.address) {
        Some(Address::Evm(bytes)) => Some(bytes),
        _ => None,
    };
    let fee = u32::try_from(fee).ok()?;
    Some(Address::v4_pool_id(
        bytes(base)?,
        bytes(quote)?,
        fee,
        spacing,
    ))
}

#[cfg(test)]
pub(super) mod tests;
