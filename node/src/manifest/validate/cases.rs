// cspell:word fkey
// cspell:word pkey

//! A valid set of rows, and the cases that each break it in one way: the
//! fixture both the pass's tests and the database's agreement test use, so
//! the code and the migration are held to the same rows.

#![allow(
    clippy::unwrap_used,
    clippy::panic,
    reason = "a fixture panics when a test names a row it lacks"
)]

use std::collections::BTreeMap;

use crate::manifest::rows::{
    AssetRow, ChainRow, FeeRow, ManifestRows, MarketRow, RetentionRow, TokenRow, VenueRow,
};
use crate::model::UnixMicros;

pub(crate) const BASE_USDC: &str = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
pub(crate) const BASE_EURC: &str = "0x60a3e35cc302bfa44cb288bc5a4f316fdb1adb42";
pub(crate) const SOLANA_USDC: &str = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v";
pub(crate) const AERODROME_POOL: &str = "0xcdac0d6c6c59727a65f871236188350531885c43";
pub(crate) const V4_POOL: &str =
    "0x21c67e77068de97969ba93d4aab21826d33ca12bb9f565d8496e8fda8a82ca27";
pub(crate) const ORCA_POOL: &str = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE";
pub(crate) const ROUTER: &str = "0xcf77a3ba9a5ca399b7c97c74d54e5b1beb874e43";
pub(crate) const AERODROME_MARKET: &str =
    "aerodrome-base:0xcdac0d6c6c59727a65f871236188350531885c43";

pub(crate) fn asset(symbol: &str) -> AssetRow {
    AssetRow {
        symbol: symbol.to_owned(),
    }
}

pub(crate) fn token(asset: &str, chain: &str, address: &str) -> TokenRow {
    TokenRow {
        asset: asset.to_owned(),
        chain: chain.to_owned(),
        address: address.to_owned(),
        decimals: 6,
    }
}

pub(crate) fn venue(exchange: &str, chain: Option<&str>) -> VenueRow {
    VenueRow {
        name: match chain {
            Some(chain) => format!("{exchange}-{chain}"),
            None => exchange.to_owned(),
        },
        exchange: exchange.to_owned(),
        chain: chain.map(str::to_owned),
        contracts: BTreeMap::new(),
        depth: None,
        reconcile_secs: None,
        active: true,
    }
}

/// A market whose id is derived from its venue and address, or pair.
pub(crate) fn market(venue: &str, base: &str, quote: &str, address: Option<&str>) -> MarketRow {
    let rest = address.map_or_else(|| format!("{base}-{quote}"), str::to_owned);
    MarketRow {
        id: format!("{venue}:{rest}"),
        venue: venue.to_owned(),
        base: base.to_owned(),
        quote: quote.to_owned(),
        address: address.map(str::to_owned),
        base_decimals: None,
        quote_decimals: None,
        key_fee: None,
        key_tick_spacing: None,
        active: true,
    }
}

pub(crate) fn fee(venue: &str, market: Option<&str>, taker_ppb: i32) -> FeeRow {
    FeeRow {
        venue: venue.to_owned(),
        market: market.map(str::to_owned),
        taker_ppb,
        created_at: UnixMicros(1_796_047_402_000_000),
    }
}

pub(crate) fn rule(
    venue: Option<&str>,
    after_days: i32,
    keep: &str,
    every: Option<i32>,
) -> RetentionRow {
    RetentionRow {
        venue: venue.map(str::to_owned),
        after_days,
        keep: keep.to_owned(),
        cuts_every_secs: every,
    }
}

/// Rows every rule of the first pass passes: an EVM and a Solana chain,
/// two exchanges with no chain, and a pool venue of each kind the
/// address rules tell apart.
pub(crate) fn fixture() -> ManifestRows {
    let base = ChainRow {
        name: "base".to_owned(),
        kind: "evm".to_owned(),
        chain_id: Some(8453),
        confirmations: 3,
        undo_depth: 64,
        poll_secs: Some(2),
        data_fee: "op_stack".to_owned(),
        gas_asset: "ETH".to_owned(),
    };
    let solana = ChainRow {
        name: "solana".to_owned(),
        kind: "solana".to_owned(),
        chain_id: None,
        confirmations: 0,
        undo_depth: 0,
        poll_secs: None,
        data_fee: "none".to_owned(),
        gas_asset: "SOL".to_owned(),
    };
    let mut kraken = venue("kraken", None);
    kraken.depth = Some(10);
    kraken.reconcile_secs = Some(300);
    let mut aerodrome = venue("aerodrome", Some("base"));
    aerodrome
        .contracts
        .insert("router".to_owned(), ROUTER.to_owned());
    let mut exchange = market("kraken", "ETH", "USD", None);
    exchange.base_decimals = Some(8);
    exchange.quote_decimals = Some(4);
    let mut v4 = market("uniswap-v4-base", "ETH", "USDC", Some(V4_POOL));
    v4.key_fee = Some(500);
    v4.key_tick_spacing = Some(10);
    ManifestRows {
        revision: 7,
        assets: ["ETH", "USDC", "EURC", "USD", "SOL"].map(asset).to_vec(),
        chains: vec![base, solana],
        tokens: vec![
            token("USDC", "base", BASE_USDC),
            token("EURC", "base", BASE_EURC),
            token("USDC", "solana", SOLANA_USDC),
        ],
        venues: vec![
            kraken,
            venue("coinbase", None),
            aerodrome,
            venue("uniswap-v4", Some("base")),
            venue("orca", Some("solana")),
        ],
        markets: vec![
            exchange,
            market("aerodrome-base", "EURC", "USDC", Some(AERODROME_POOL)),
            v4,
            market("orca-solana", "SOL", "USDC", Some(ORCA_POOL)),
        ],
        fees: vec![
            fee("kraken", None, 2_600_000),
            fee("kraken", Some("kraken:ETH-USD"), 1_000_000),
        ],
        retention: vec![
            rule(None, 0, "all", None),
            rule(None, 30, "cuts", None),
            rule(Some("kraken"), 0, "all", None),
            rule(Some("kraken"), 7, "cuts", Some(60)),
            rule(Some("kraken"), 90, "none", None),
        ],
    }
}

pub(crate) fn chain_mut<'a>(rows: &'a mut ManifestRows, name: &str) -> &'a mut ChainRow {
    rows.chains.iter_mut().find(|c| c.name == name).unwrap()
}

pub(crate) fn token_mut<'a>(rows: &'a mut ManifestRows, key: &str) -> &'a mut TokenRow {
    rows.tokens.iter_mut().find(|t| t.key() == key).unwrap()
}

pub(crate) fn venue_mut<'a>(rows: &'a mut ManifestRows, name: &str) -> &'a mut VenueRow {
    rows.venues.iter_mut().find(|v| v.name == name).unwrap()
}

pub(crate) fn market_mut<'a>(rows: &'a mut ManifestRows, id: &str) -> &'a mut MarketRow {
    rows.markets.iter_mut().find(|m| m.id == id).unwrap()
}

pub(crate) fn fee_mut<'a>(rows: &'a mut ManifestRows, key: &str) -> &'a mut FeeRow {
    rows.fees.iter_mut().find(|f| f.key() == key).unwrap()
}

pub(crate) fn rule_mut<'a>(rows: &'a mut ManifestRows, key: &str) -> &'a mut RetentionRow {
    rows.retention.iter_mut().find(|r| r.key() == key).unwrap()
}

/// Moves the Aerodrome market to `address`, its id following.
pub(crate) fn move_pool(rows: &mut ManifestRows, address: &str) {
    let m = market_mut(rows, AERODROME_MARKET);
    m.address = Some(address.to_owned());
    m.id = format!("aerodrome-base:{address}");
}

/// One way to break the fixture: the change, and the one line the pass
/// gives for it.
pub(crate) struct Case {
    pub(crate) line: &'static str,
    pub(crate) change: fn(&mut ManifestRows),
}

/// A `V1` case: also the name of the check, key or index the database
/// refuses the same rows by.
pub(crate) struct SqlCase {
    pub(crate) sql: &'static str,
    pub(crate) case: Case,
}

macro_rules! sql {
    ($sql:literal, $line:literal, $change:expr) => {
        SqlCase {
            sql: $sql,
            case: Case {
                line: $line,
                change: $change,
            },
        }
    };
}

/// One case per `V1` line, by its SQL name.
pub(crate) fn v1_cases() -> Vec<SqlCase> {
    vec![
        sql!(
            "manifest_asset_pkey",
            "error: V1: asset ETH: the symbol appears twice",
            |r| r.assets.push(asset("ETH"))
        ),
        sql!(
            "symbol_shape",
            "error: V1: asset E: not a letter then 1 to 9 letters or digits",
            |r| r.assets.push(asset("E"))
        ),
        sql!(
            "manifest_asset_symbol_ignoring_case",
            "error: V1: asset Eth: differs from ETH only by capitals",
            |r| r.assets.push(asset("Eth"))
        ),
        sql!(
            "manifest_chain_pkey",
            "error: V1: chain base: the name appears twice",
            |r| {
                let mut again = chain_mut(r, "base").clone();
                again.chain_id = Some(1);
                r.chains.push(again);
            }
        ),
        sql!(
            "name_shape",
            "error: V1: chain Base1: not a lower-case letter then 1 to 19 more or digits",
            |r| {
                let mut other = chain_mut(r, "base").clone();
                other.name = "Base1".to_owned();
                r.chains.push(other);
            }
        ),
        sql!(
            "kind_shape",
            "error: V1: chain base: kind is not a lower-case word of 2 to 20",
            |r| chain_mut(r, "base").kind = "EVM".to_owned()
        ),
        sql!(
            "chain_id_positive",
            "error: V1: chain base: chain_id is not above zero",
            |r| chain_mut(r, "base").chain_id = Some(0)
        ),
        sql!(
            "confirmations_not_negative",
            "error: V1: chain base: confirmations is below zero",
            |r| chain_mut(r, "base").confirmations = -1
        ),
        sql!(
            "undo_depth_not_negative",
            "error: V1: chain base: undo_depth is below zero",
            |r| chain_mut(r, "base").undo_depth = -1
        ),
        sql!(
            "poll_secs_positive",
            "error: V1: chain base: poll_secs is not above zero",
            |r| chain_mut(r, "base").poll_secs = Some(0)
        ),
        sql!(
            "data_fee_shape",
            "error: V1: chain base: data_fee is not a lower-case word of 2 to 20",
            |r| chain_mut(r, "base").data_fee = "Op".to_owned()
        ),
        sql!(
            "manifest_chain_gas_asset_fkey",
            "error: V1: chain base: gas_asset XYZ is not an asset",
            |r| chain_mut(r, "base").gas_asset = "XYZ".to_owned()
        ),
        sql!(
            "manifest_token_pkey",
            "error: V1: token USDC@base: the asset has two rows on this chain",
            |r| r.tokens.push(token(
                "USDC",
                "base",
                "0x1111111111111111111111111111111111111111"
            ))
        ),
        sql!(
            "address_is_unique_on_chain",
            "error: V1: token USDC@base: the address is also ETH's",
            |r| r.tokens.push(token("ETH", "base", BASE_USDC))
        ),
        sql!(
            "address_shape",
            "error: V1: token USDC@base: the address is not 32 to 66 letters and digits",
            |r| token_mut(r, "USDC@base").address = "0x8335".to_owned()
        ),
        sql!(
            "hex_address_is_lower_case",
            "error: V1: token USDC@base: a 0x address has a capital",
            |r| token_mut(r, "USDC@base").address =
                "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913".to_owned()
        ),
        sql!(
            "decimals_range",
            "error: V1: token USDC@base: decimals is not 0 to 36",
            |r| token_mut(r, "USDC@base").decimals = 37
        ),
        sql!(
            "manifest_token_asset_fkey",
            "error: V1: token XYZ@base: XYZ is not an asset",
            |r| r.tokens.push(token(
                "XYZ",
                "base",
                "0x2222222222222222222222222222222222222222"
            ))
        ),
        sql!(
            "manifest_token_chain_fkey",
            "error: V1: token USDC@nowhere: nowhere is not a chain",
            |r| r.tokens.push(token("USDC", "nowhere", BASE_USDC))
        ),
        sql!(
            "manifest_venue_pkey",
            "error: V1: venue kraken: the name appears twice",
            |r| r.venues.push(venue("kraken", None))
        ),
        sql!(
            "exchange_shape",
            "error: V1: venue Kraken: exchange is not lower-case words and hyphens",
            |r| r.venues.push(venue("Kraken", None))
        ),
        // A venue's name is its exchange's, so the exchange is its prefix.
        sql!(
            "name_is_derived",
            "error: V1: venue coinbase-base: the name is not its exchange and chain",
            |r| {
                let mut other = venue("kraken", Some("base"));
                other.name = "coinbase-base".to_owned();
                r.venues.push(other);
            }
        ),
        sql!(
            "manifest_venue_chain_fkey",
            "error: V1: venue orca-nowhere: nowhere is not a chain",
            |r| r.venues.push(venue("orca", Some("nowhere")))
        ),
        sql!(
            "contracts_need_a_chain",
            "error: V1: venue kraken: contracts on a venue with no chain",
            |r| {
                venue_mut(r, "kraken")
                    .contracts
                    .insert("router".to_owned(), ROUTER.to_owned());
            }
        ),
        sql!(
            "depth_positive",
            "error: V1: venue kraken: depth is not above zero",
            |r| venue_mut(r, "kraken").depth = Some(0)
        ),
        sql!(
            "reconcile_secs_positive",
            "error: V1: venue kraken: reconcile_secs is not above zero",
            |r| venue_mut(r, "kraken").reconcile_secs = Some(0)
        ),
        sql!(
            "manifest_market_pkey",
            "error: V1: market aerodrome-base:0xcdac0d6c6c59727a65f871236188350531885c43: \
             the id appears twice",
            |r| {
                let mut again = market_mut(r, AERODROME_MARKET).clone();
                again.active = false;
                r.markets.push(again);
            }
        ),
        sql!(
            "manifest_market_venue_fkey",
            "error: V1: market nowhere-base:0xcdac0d6c6c59727a65f871236188350531885c43: \
             nowhere-base is not a venue",
            |r| {
                let m = market_mut(r, AERODROME_MARKET);
                m.venue = "nowhere-base".to_owned();
                m.id = format!("nowhere-base:{AERODROME_POOL}");
            }
        ),
        sql!(
            "manifest_market_base_fkey",
            "error: V1: market aerodrome-base:0xcdac0d6c6c59727a65f871236188350531885c43: \
             XYZ is not an asset",
            |r| market_mut(r, AERODROME_MARKET).base = "XYZ".to_owned()
        ),
        sql!(
            "manifest_market_quote_fkey",
            "error: V1: market aerodrome-base:0xcdac0d6c6c59727a65f871236188350531885c43: \
             XYZ is not an asset",
            |r| market_mut(r, AERODROME_MARKET).quote = "XYZ".to_owned()
        ),
        // The id names another venue than the row's.
        sql!(
            "id_is_derived",
            "error: V1: market kraken:0xcdac0d6c6c59727a65f871236188350531885c43: \
             the id is not its venue and pair, or address",
            |r| market_mut(r, AERODROME_MARKET).id = format!("kraken:{AERODROME_POOL}")
        ),
        sql!(
            "base_and_quote_differ",
            "error: V1: market aerodrome-base:0xcdac0d6c6c59727a65f871236188350531885c43: \
             base and quote are the same",
            |r| market_mut(r, AERODROME_MARKET).quote = "EURC".to_owned()
        ),
        sql!(
            "address_shape",
            "error: V1: market aerodrome-base:0xcdac: \
             the address is not 32 to 66 letters and digits",
            |r| move_pool(r, "0xcdac")
        ),
        sql!(
            "hex_address_is_lower_case",
            "error: V1: market aerodrome-base:0xCDAC0d6c6c59727a65f871236188350531885c43: \
             a 0x address has a capital",
            |r| move_pool(r, "0xCDAC0d6c6c59727a65f871236188350531885c43")
        ),
        sql!(
            "decimals_come_as_a_pair",
            "error: V1: market kraken:ETH-USD: one of the two decimals is unset",
            |r| market_mut(r, "kraken:ETH-USD").quote_decimals = None
        ),
        sql!(
            "base_decimals_range",
            "error: V1: market kraken:ETH-USD: base_decimals is not 0 to 36",
            |r| market_mut(r, "kraken:ETH-USD").base_decimals = Some(37)
        ),
        sql!(
            "quote_decimals_range",
            "error: V1: market kraken:ETH-USD: quote_decimals is not 0 to 36",
            |r| market_mut(r, "kraken:ETH-USD").quote_decimals = Some(-1)
        ),
        sql!(
            "key_comes_as_a_pair",
            "error: V1: market uniswap-v4-base:0x21c67e77068de97969ba93d4aab21826d33ca12bb9f565d8496e8fda8a82ca27: \
             one of the two key columns is unset",
            |r| market_mut(r, &format!("uniswap-v4-base:{V4_POOL}")).key_tick_spacing = None
        ),
        sql!(
            "key_fee_not_negative",
            "error: V1: market uniswap-v4-base:0x21c67e77068de97969ba93d4aab21826d33ca12bb9f565d8496e8fda8a82ca27: \
             key_fee is below zero",
            |r| market_mut(r, &format!("uniswap-v4-base:{V4_POOL}")).key_fee = Some(-1)
        ),
        sql!(
            "key_tick_spacing_positive",
            "error: V1: market uniswap-v4-base:0x21c67e77068de97969ba93d4aab21826d33ca12bb9f565d8496e8fda8a82ca27: \
             key_tick_spacing is not above zero",
            |r| market_mut(r, &format!("uniswap-v4-base:{V4_POOL}")).key_tick_spacing = Some(0)
        ),
        sql!(
            "manifest_fee_venue_fkey",
            "error: V1: fee nowhere: nowhere is not a venue",
            |r| r.fees.push(fee("nowhere", None, 0))
        ),
        sql!(
            "manifest_fee_market_fkey",
            "error: V1: fee kraken:SOL-USD: kraken:SOL-USD is not a market",
            |r| r.fees.push(fee("kraken", Some("kraken:SOL-USD"), 0))
        ),
        sql!(
            "one_fee_per_scope",
            "error: V1: fee kraken: a second fee row for the same scope",
            |r| r.fees.push(fee("kraken", None, 5))
        ),
        sql!(
            "market_is_of_venue",
            "error: V1: fee kraken:ETH-USD: the market is not on this venue",
            |r| r.fees.push(fee("coinbase", Some("kraken:ETH-USD"), 0))
        ),
        sql!(
            "taker_ppb_range",
            "error: V1: fee kraken: taker_ppb is not 0 to 1000000000",
            |r| fee_mut(r, "kraken").taker_ppb = 1_000_000_001
        ),
        sql!(
            "manifest_retention_venue_fkey",
            "error: V1: retention nowhere/0: nowhere is not a venue",
            |r| r.retention.push(rule(Some("nowhere"), 0, "all", None))
        ),
        sql!(
            "one_rule_per_age",
            "error: V1: retention */0: a second rule for the same age",
            |r| r.retention.push(rule(None, 0, "all", None))
        ),
        sql!(
            "keep_shape",
            "error: V1: retention */30: keep is not a lower-case word of 1 to 20",
            |r| rule_mut(r, "*/30").keep = "Cuts".to_owned()
        ),
        sql!(
            "after_days_not_negative",
            "error: V1: retention */-1: after_days is below zero",
            |r| r.retention.push(rule(None, -1, "all", None))
        ),
        sql!(
            "cuts_every_secs_positive",
            "error: V1: retention kraken/7: cuts_every_secs is not above zero",
            |r| rule_mut(r, "kraken/7").cuts_every_secs = Some(0)
        ),
    ]
}

/// One case per line of the other rules of the first pass.
pub(crate) fn other_cases() -> Vec<Case> {
    let case = |line: &'static str, change: fn(&mut ManifestRows)| Case { line, change };
    vec![
        case(
            "error: V2: token USDC@base: the address is not 0x and 40 hex digits",
            |r| token_mut(r, "USDC@base").address = format!("{BASE_USDC}00"),
        ),
        case(
            "error: V2: token USDC@solana: the address is not a Solana address",
            |r| token_mut(r, "USDC@solana").address = "0PjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v".to_owned(),
        ),
        case(
            "error: V2: market aerodrome-base:0x21c67e77068de97969ba93d4aab21826d33ca12bb9f565d8496e8fda8a82ca27: \
             the address is not 0x and 40 hex digits",
            |r| move_pool(r, V4_POOL),
        ),
        case(
            "error: V2: market uniswap-v4-base:0xcdac0d6c6c59727a65f871236188350531885c43: \
             the address is not 0x and 64 hex digits",
            |r| {
                let m = market_mut(r, &format!("uniswap-v4-base:{V4_POOL}"));
                m.address = Some(AERODROME_POOL.to_owned());
                m.id = format!("uniswap-v4-base:{AERODROME_POOL}");
            },
        ),
        case(
            "error: V2: market orca-solana:Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu4: \
             the address is not a Solana address",
            |r| {
                let m = market_mut(r, &format!("orca-solana:{ORCA_POOL}"));
                let short = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu4";
                m.address = Some(short.to_owned());
                m.id = format!("orca-solana:{short}");
            },
        ),
        case(
            "error: V2: venue aerodrome-base: contract router: \
             the address is not 0x and 40 hex digits",
            |r| {
                venue_mut(r, "aerodrome-base")
                    .contracts
                    .insert("router".to_owned(), "0xcf77".to_owned());
            },
        ),
        case(
            "error: V2: venue orca-solana: contract program: \
             the address is not a Solana address",
            |r| {
                venue_mut(r, "orca-solana")
                    .contracts
                    .insert("program".to_owned(), ROUTER.to_owned());
            },
        ),
        case(
            "error: V5: fee aerodrome-base: the venue has a chain; a pool's fee is read from the pool",
            |r| r.fees.push(fee("aerodrome-base", None, 0)),
        ),
        case(
            "error: V7: retention aerodrome-base/0: the venue has a chain",
            |r| r.retention.push(rule(Some("aerodrome-base"), 0, "all", None)),
        ),
        case(
            "error: V7: retention */30: keep some is not a word this binary knows",
            |r| rule_mut(r, "*/30").keep = "some".to_owned(),
        ),
        case(
            "error: V7: retention */0: cuts_every_secs is set and keep is not cuts",
            |r| rule_mut(r, "*/0").cuts_every_secs = Some(60),
        ),
        case(
            "error: V8: retention kraken/90: keeps more than the rule at 7 days",
            |r| rule_mut(r, "kraken/90").keep = "all".to_owned(),
        ),
    ]
}
