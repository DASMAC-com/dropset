// cspell:word newkind

#![allow(
    clippy::indexing_slicing,
    clippy::panic,
    clippy::unwrap_used,
    reason = "a test panics to fail"
)]

use std::collections::{BTreeMap, BTreeSet};

use super::super::cases::{
    asset, fee, market, market_mut, rule, token, venue, venue_mut, AERODROME_MARKET,
    AERODROME_POOL, BASE_EURC, BASE_USDC, ORCA_POOL, SOLANA_USDC, V4_POOL,
};
use crate::manifest::rows::{ChainRow, FeeRow, ManifestRows, MarketRow, TokenRow, VenueRow};
use crate::manifest::{
    validate, Address, ChainKind, ChainSpec, DataFee, HandFee, Keep, LeftOut, Manifest, MarketSpec,
    PoolRef, RetentionRule, Table, V4Key, VenueSpec,
};
use crate::model::{AssetId, ChainName, Exchange, FeeRate, MarketId, Token, UnixMicros, VenueId};

/// USDC on Ethereum mainnet, a side of the real Uniswap v4 pool.
const ETH_USDC: &str = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48";
/// Native ETH, the zero address in Uniswap v4.
const NATIVE_ETH: &str = "0x0000000000000000000000000000000000000000";
/// The wrapped SOL mint.
const SOL_MINT: &str = "So11111111111111111111111111111111111111112";
/// The Whirlpool program, Orca's one contract.
const WHIRLPOOL_PROGRAM: &str = "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc";
/// When the market's own fee was set, apart from the venue's.
const MARKET_FEE_SET_AT: u64 = 1_796_133_802_000_000;
const V3_POOL: &str = "0x3333333333333333333333333333333333333333";
const ORCA_MARKET: &str = "orca-solana:Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE";
const V3_MARKET: &str = "uniswap-v3-base:0x3333333333333333333333333333333333333333";
const V4_MARKET: &str =
    "uniswap-v4-ethereum:0x21c67e77068de97969ba93d4aab21826d33ca12bb9f565d8496e8fda8a82ca27";

/// A contract address, distinct for each `n`.
fn contract(n: u8) -> String {
    format!("0x{n:040x}")
}

fn chain(name: &str, kind: &str, chain_id: Option<i64>, data_fee: &str, gas: &str) -> ChainRow {
    ChainRow {
        name: name.to_owned(),
        kind: kind.to_owned(),
        chain_id,
        confirmations: 3,
        undo_depth: 64,
        poll_secs: None,
        data_fee: data_fee.to_owned(),
        gas_asset: gas.to_owned(),
    }
}

fn with_contracts(mut v: VenueRow, names: &[&str]) -> VenueRow {
    for (n, name) in (1u8..).zip(names) {
        v.contracts.insert((*name).to_owned(), contract(n));
    }
    v
}

fn decimals(mut m: MarketRow, base: i16, quote: i16) -> MarketRow {
    m.base_decimals = Some(base);
    m.quote_decimals = Some(quote);
    m
}

fn token_of(asset: &str, chain: &str, address: &str, decimals: i16) -> TokenRow {
    TokenRow {
        decimals,
        ..token(asset, chain, address)
    }
}

/// The first list's shape: one exchange venue with two markets, a Solana
/// pool venue, and a `uniswap-v3`, a `uniswap-v4` and an `aerodrome`
/// venue, every rule of both passes passed: the rows a test that needs a
/// manifest that loads starts from.
pub(crate) fn rows() -> ManifestRows {
    let mut ethereum = chain("ethereum", "evm", Some(1), "none", "ETH");
    ethereum.poll_secs = Some(12);
    let mut v3 = with_contracts(
        venue("uniswap-v3", Some("base")),
        &["factory", "quoter", "tick_lens"],
    );
    v3.reconcile_secs = Some(120);
    let mut orca = venue("orca", Some("solana"));
    orca.contracts
        .insert("program".to_owned(), WHIRLPOOL_PROGRAM.to_owned());
    let mut v4 = market("uniswap-v4-ethereum", "ETH", "USDC", Some(V4_POOL));
    v4.key_fee = Some(500);
    v4.key_tick_spacing = Some(10);
    ManifestRows {
        revision: 12,
        assets: ["ETH", "USDC", "EURC", "USD", "SOL"].map(asset).to_vec(),
        chains: vec![
            chain("base", "evm", Some(8453), "op_stack", "ETH"),
            ethereum,
            chain("solana", "solana", None, "none", "SOL"),
        ],
        tokens: vec![
            token("USDC", "base", BASE_USDC),
            token("EURC", "base", BASE_EURC),
            token("USDC", "solana", SOLANA_USDC),
            token_of("SOL", "solana", SOL_MINT, 9),
            token_of("ETH", "ethereum", NATIVE_ETH, 18),
            token("USDC", "ethereum", ETH_USDC),
        ],
        venues: vec![
            venue("kraken", None),
            orca,
            v3,
            with_contracts(
                venue("uniswap-v4", Some("ethereum")),
                &["pool_manager", "state_view", "quoter"],
            ),
            with_contracts(venue("aerodrome", Some("base")), &["factory", "quoter"]),
        ],
        // Kraken's two markets out of id order, which the build puts back.
        markets: vec![
            decimals(market("kraken", "EURC", "USD", None), 6, 4),
            decimals(market("kraken", "ETH", "USD", None), 8, 4),
            market("orca-solana", "SOL", "USDC", Some(ORCA_POOL)),
            market("uniswap-v3-base", "EURC", "USDC", Some(V3_POOL)),
            v4,
            market("aerodrome-base", "EURC", "USDC", Some(AERODROME_POOL)),
        ],
        // Each fee set at its own time.
        fees: vec![
            FeeRow {
                created_at: UnixMicros(MARKET_FEE_SET_AT),
                ..fee("kraken", Some("kraken:ETH-USD"), 1_000_000)
            },
            fee("kraken", None, 2_600_000),
        ],
        retention: vec![
            rule(Some("kraken"), 7, "cuts", Some(60)),
            rule(None, 30, "cuts", None),
            rule(Some("kraken"), 0, "all", None),
            rule(None, 0, "all", None),
        ],
    }
}

fn rpc() -> BTreeSet<String> {
    ["base", "ethereum", "solana"].map(str::to_owned).into()
}

/// The rows and the chains with an RPC variable, which a case changes.
struct Setup {
    rows: ManifestRows,
    rpc: BTreeSet<String>,
}

impl Setup {
    fn new() -> Setup {
        Setup {
            rows: rows(),
            rpc: rpc(),
        }
    }

    fn lines(&self) -> Vec<String> {
        match validate(&self.rows, &self.rpc) {
            Ok(_) => Vec::new(),
            Err(violations) => violations.iter().map(ToString::to_string).collect(),
        }
    }

    fn manifest(&self) -> Manifest {
        validate(&self.rows, &self.rpc).unwrap()
    }

    fn venue(&mut self, name: &str) -> &mut VenueRow {
        venue_mut(&mut self.rows, name)
    }

    fn market(&mut self, id: &str) -> &mut MarketRow {
        market_mut(&mut self.rows, id)
    }

    fn chain(&mut self, name: &str) -> &mut ChainRow {
        self.rows
            .chains
            .iter_mut()
            .find(|c| c.name == name)
            .unwrap()
    }

    /// Adds a venue that is on, with one market.
    fn add(&mut self, v: VenueRow, m: MarketRow) {
        self.rows.venues.push(v);
        self.rows.markets.push(m);
    }
}

/// A pool address on Base no row uses.
const SPARE_POOL: &str = "0x4444444444444444444444444444444444444444";
/// A Solana address no row uses.
const SPARE_SOLANA: &str = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM";

/// One way to break the rows: the one line `validate` gives for it, and
/// the change.
type Case = (String, fn(&mut Setup));

fn cases() -> Vec<Case> {
    let line = |text: &str| text.to_owned();
    let off_by_one = Address::v4_pool_id(
        [0; 20],
        match Address::parse_evm(ETH_USDC) {
            Some(Address::Evm(bytes)) => bytes,
            _ => panic!("USDC's address parses"),
        },
        501,
        10,
    );
    let kraken_pool = format!("kraken:{}", "ab".repeat(20));
    vec![
        (
            line("error: V9: venue newdex: exchange newdex is not one this binary knows"),
            |s| {
                s.add(
                    venue("newdex", None),
                    decimals(market("newdex", "ETH", "USD", None), 8, 4),
                )
            },
        ),
        (
            line("error: V10: chain solana: kind newkind is not one this binary knows"),
            |s| s.chain("solana").kind = "newkind".to_owned(),
        ),
        (
            line("error: V10: chain base: an evm chain states no chain_id"),
            |s| s.chain("base").chain_id = None,
        ),
        (
            line("error: V10: chain solana: a solana chain states a chain_id"),
            |s| s.chain("solana").chain_id = Some(101),
        ),
        (
            line("error: V24: chain base: data_fee arbitrum is not a word this binary knows"),
            |s| s.chain("base").data_fee = "arbitrum".to_owned(),
        ),
        (
            line("error: V24: chain solana: a solana chain states a data_fee"),
            |s| s.chain("solana").data_fee = "op_stack".to_owned(),
        ),
        (
            line("error: V25: chain solana: a solana chain states poll_secs"),
            |s| s.chain("solana").poll_secs = Some(1),
        ),
        (
            line("error: V11: venue orca-base: orca needs a solana chain"),
            |s| {
                s.add(
                    with_contracts(venue("orca", Some("base")), &["program"]),
                    market("orca-base", "EURC", "USDC", Some(SPARE_POOL)),
                )
            },
        ),
        (
            line("error: V11: venue aerodrome-solana: aerodrome needs an evm chain"),
            |s| {
                let mut v = venue("aerodrome", Some("solana"));
                v.contracts
                    .insert("factory".to_owned(), SOLANA_USDC.to_owned());
                v.contracts
                    .insert("quoter".to_owned(), SOLANA_USDC.to_owned());
                let m = market("aerodrome-solana", "SOL", "USDC", Some(SPARE_SOLANA));
                s.add(v, m);
            },
        ),
        (
            line("error: V11: venue kraken-base: kraken takes no chain"),
            |s| {
                s.add(
                    venue("kraken", Some("base")),
                    decimals(market("kraken-base", "ETH", "USD", None), 8, 4),
                )
            },
        ),
        (
            line("error: V12: market uniswap-v3-base:EURC-USDC: a pool market has no address"),
            |s| {
                let m = s.market(V3_MARKET);
                m.address = None;
                m.id = "uniswap-v3-base:EURC-USDC".to_owned();
            },
        ),
        (
            format!("error: V12: market {AERODROME_MARKET}: a pool market states decimals"),
            |s| {
                let m = s.market(AERODROME_MARKET);
                m.base_decimals = Some(6);
                m.quote_decimals = Some(6);
            },
        ),
        (
            format!("error: V12: market {ORCA_MARKET}: no token row for SOL on this chain"),
            |s| s.rows.tokens.retain(|t| t.asset != "SOL"),
        ),
        (
            format!("error: V12: market {kraken_pool}: an exchange market has an address"),
            |s| {
                let address = "ab".repeat(20);
                let m = decimals(market("kraken", "EURC", "USD", Some(&address)), 6, 4);
                s.rows.markets.push(m);
            },
        ),
        (
            line("error: V12: market kraken:EURC-USD: an exchange market states no decimals"),
            |s| {
                let m = s.market("kraken:EURC-USD");
                m.base_decimals = None;
                m.quote_decimals = None;
            },
        ),
        (
            format!("error: V13: market {V4_MARKET}: a uniswap-v4 market states no key"),
            |s| {
                let m = s.market(V4_MARKET);
                m.key_fee = None;
                m.key_tick_spacing = None;
            },
        ),
        (
            format!("error: V13: market {V4_MARKET}: key_fee is above 1000000"),
            |s| s.market(V4_MARKET).key_fee = Some(1_000_001),
        ),
        (
            format!("error: V13: market {V4_MARKET}: key_tick_spacing is above 32767"),
            |s| s.market(V4_MARKET).key_tick_spacing = Some(32_768),
        ),
        (
            format!(
                "error: V13: market {V4_MARKET}: the address is not the pool id of this key, \
                 which is {off_by_one}"
            ),
            |s| s.market(V4_MARKET).key_fee = Some(501),
        ),
        (
            format!("error: V13: market {AERODROME_MARKET}: a key is for uniswap-v4 only"),
            |s| {
                let m = s.market(AERODROME_MARKET);
                m.key_fee = Some(500);
                m.key_tick_spacing = Some(10);
            },
        ),
        (
            line("error: V14: venue uniswap-v3-base: contract tick_lens is missing"),
            |s| {
                s.venue("uniswap-v3-base").contracts.remove("tick_lens");
            },
        ),
        (
            line("error: V14: venue aerodrome-base: contract router is not one this exchange uses"),
            |s| {
                s.venue("aerodrome-base")
                    .contracts
                    .insert("router".to_owned(), contract(9));
            },
        ),
        (
            line("error: V15: venue aerodrome-base: depth is for kraken only"),
            |s| s.venue("aerodrome-base").depth = Some(10),
        ),
        (
            line("error: V15: venue kraken: depth 50 is not one kraken offers"),
            |s| s.venue("kraken").depth = Some(50),
        ),
        (
            line("error: V15: venue kraken: reconcile_secs is for pools only"),
            |s| s.venue("kraken").reconcile_secs = Some(60),
        ),
        (
            line("error: V16: chain ethereum: the chain is in use and has no RPC variable"),
            |s| {
                s.rpc.remove("ethereum");
            },
        ),
    ]
}

#[test]
fn the_rows_build() {
    assert_eq!(Setup::new().lines(), Vec::<String>::new());
}

#[test]
fn each_case_gives_exactly_its_line() {
    for (line, change) in cases() {
        let mut setup = Setup::new();
        change(&mut setup);
        assert_eq!(setup.lines(), std::slice::from_ref(&line), "{line}");
    }
}

#[test]
fn every_rule_text_has_a_case() {
    // The texts of V9 to V16, V24 and V25, one each.
    assert_eq!(cases().len(), 26);
}

#[test]
fn orca_takes_program_and_nothing_else() {
    let mut setup = Setup::new();
    setup.venue("orca-solana").contracts.remove("program");
    assert_eq!(
        setup.lines(),
        ["error: V14: venue orca-solana: contract program is missing"]
    );

    let mut setup = Setup::new();
    setup
        .venue("orca-solana")
        .contracts
        .insert("factory".to_owned(), SOLANA_USDC.to_owned());
    assert_eq!(
        setup.lines(),
        ["error: V14: venue orca-solana: contract factory is not one this exchange uses"]
    );
}

#[test]
fn no_case_is_judged_when_nothing_is_on() {
    // Every case's mistake is on a row only a market that is on leads to,
    // so switching off every market, or every venue, silences it, and the
    // manifest then holds no chain and no venue.
    for (line, change) in cases() {
        for off in [
            |r: &mut ManifestRows| r.markets.iter_mut().for_each(|m| m.active = false),
            |r: &mut ManifestRows| r.venues.iter_mut().for_each(|v| v.active = false),
        ] {
            let mut setup = Setup::new();
            change(&mut setup);
            off(&mut setup.rows);
            let manifest = validate(&setup.rows, &setup.rpc).unwrap_or_else(|v| {
                panic!("{line}: {v:?}");
            });
            assert!(manifest.chains.is_empty(), "{line}");
            assert!(manifest.venues.is_empty(), "{line}");
        }
    }
}

#[test]
fn a_bad_row_off_is_absent_while_the_rest_build() {
    // The `V9` venue with its own market off: the rest builds without it.
    let mut setup = Setup::new();
    let mut m = decimals(market("newdex", "ETH", "USD", None), 8, 4);
    m.active = false;
    setup.add(venue("newdex", None), m);
    let manifest = setup.manifest();
    assert_eq!(manifest.venues.len(), 5);
    assert!(manifest.venues.keys().all(|id| id.as_str() != "newdex"));

    // A chain of a kind this binary does not know, which no market uses.
    let mut setup = Setup::new();
    setup
        .rows
        .chains
        .push(chain("unused", "newkind", None, "arbitrum", "ETH"));
    let manifest = setup.manifest();
    assert_eq!(manifest.chains.len(), 3);

    // The `V11` venue switched off itself, its market still active.
    let mut setup = Setup::new();
    let mut v = venue("kraken", Some("base"));
    v.active = false;
    setup.add(v, decimals(market("kraken-base", "ETH", "USD", None), 8, 4));
    assert_eq!(setup.manifest().venues.len(), 5);
}

#[test]
fn an_active_venue_with_no_market_on_is_absent() {
    let mut setup = Setup::new();
    for id in ["kraken:ETH-USD", "kraken:EURC-USD"] {
        setup.market(id).active = false;
    }
    // A depth Kraken does not offer goes unjudged: the venue counts as off.
    setup.venue("kraken").depth = Some(50);
    let manifest = setup.manifest();
    assert!(!manifest.venues.contains_key(&vid("kraken")));
    assert_eq!(manifest.venues.len(), 4);
    // Its fee and retention rows are kept: its exchange is known.
    assert_eq!(manifest.fees.len(), 2);
    assert_eq!(manifest.retention.len(), 4);
}

#[test]
fn a_real_v4_pool_and_native_eth_pass() {
    // The fixture's `uniswap-v4` market is the Uniswap v4 ETH/USDC pool
    // on Ethereum mainnet at a 0.05% fee (500 millionths) and a tick
    // spacing of 10, with no hook. Its id is the chain's, as GeckoTerminal
    // lists the pool, read 2026-12-10:
    // https://www.geckoterminal.com/eth/pools/0x21c67e77068de97969ba93d4aab21826d33ca12bb9f565d8496e8fda8a82ca27
    // Its ETH side is native ETH, the zero address. The case keyed one
    // unit off in the fee is refused with the computed id, in the cases.
    let manifest = Setup::new().manifest();
    let pool = manifest.venues[&vid("uniswap-v4-ethereum")].markets[0]
        .pool
        .clone()
        .unwrap();
    assert_eq!(pool.address.to_string(), V4_POOL);
    assert_eq!(pool.base_token, Address::Evm([0; 20]));
    assert_eq!(
        pool.v4_key,
        Some(V4Key {
            fee: 500,
            tick_spacing: 10
        })
    );
}

#[test]
fn a_key_past_a_limit_gets_no_pool_id_line() {
    let mut setup = Setup::new();
    let m = setup.market(V4_MARKET);
    m.key_fee = Some(2_000_000);
    m.key_tick_spacing = Some(40_000);
    assert_eq!(
        setup.lines(),
        [
            format!("error: V13: market {V4_MARKET}: key_fee is above 1000000"),
            format!("error: V13: market {V4_MARKET}: key_tick_spacing is above 32767"),
        ]
    );
}

#[test]
fn a_row_the_first_pass_reports_is_not_judged_again() {
    // A token misspelled on the v4 pool's chain: its `V2` line alone, no
    // `V13` pool id line built on its address.
    let mut setup = Setup::new();
    setup
        .rows
        .tokens
        .iter_mut()
        .find(|t| t.key() == "USDC@ethereum")
        .unwrap()
        .address = format!("{ETH_USDC}00");
    assert_eq!(
        setup.lines(),
        ["error: V2: token USDC@ethereum: the address is not 0x and 40 hex digits"]
    );
    // A venue reported for its name: none of its own rules, or its
    // markets', run.
    let mut setup = Setup::new();
    let v = setup.venue("aerodrome-base");
    v.depth = Some(10);
    v.chain = Some("ethereum".to_owned());
    let lines = setup.lines();
    assert!(
        lines.iter().all(|line| line.starts_with("error: V1:")),
        "{lines:?}"
    );
    // A token row given twice: its `V1` line alone, no `V12` "no token
    // row" on the two markets that use it.
    let mut setup = Setup::new();
    setup.rows.tokens.push(token("EURC", "base", BASE_EURC));
    assert_eq!(
        setup.lines(),
        ["error: V1: token EURC@base: the asset has two rows on this chain"]
    );
}

#[test]
fn a_chain_is_judged_beside_a_venue_reported_for_its_own_column() {
    // The v4 venue reported for its depth, its chain without an RPC
    // variable: the chain's own line is given too.
    let mut setup = Setup::new();
    setup.venue("uniswap-v4-ethereum").depth = Some(0);
    setup.rpc.remove("ethereum");
    assert_eq!(
        setup.lines(),
        [
            "error: V16: chain ethereum: the chain is in use and has no RPC variable",
            "error: V1: venue uniswap-v4-ethereum: depth is not above zero",
        ]
    );
}

fn vid(text: &str) -> VenueId {
    VenueId::parse(text).unwrap()
}

fn mid(text: &str) -> MarketId {
    MarketId::parse(text).unwrap()
}

fn tok(asset: &str, decimals: u8) -> Token {
    Token {
        asset: AssetId::parse(asset).unwrap(),
        decimals,
    }
}

fn evm(text: &str) -> Address {
    Address::parse_evm(text).unwrap()
}

fn chain_spec(name: &str, kind: ChainKind, id: Option<u64>, data_fee: DataFee) -> ChainSpec {
    ChainSpec {
        name: ChainName::parse(name).unwrap(),
        kind,
        chain_id: id,
        confirmations: 3,
        undo_depth: 64,
        poll_secs: None,
        data_fee,
        gas_asset: AssetId::parse(if kind == ChainKind::Solana {
            "SOL"
        } else {
            "ETH"
        })
        .unwrap(),
    }
}

fn venue_spec(
    id: &str,
    exchange: Exchange,
    chain: Option<&str>,
    contracts: &[&str],
    markets: Vec<MarketSpec>,
) -> VenueSpec {
    VenueSpec {
        id: vid(id),
        exchange,
        chain: chain.map(|c| ChainName::parse(c).unwrap()),
        contracts: (1u8..)
            .zip(contracts)
            .map(|(n, name)| ((*name).to_owned(), evm(&contract(n))))
            .collect(),
        depth: None,
        reconcile_secs: None,
        markets,
    }
}

fn pool_market(id: &str, base: Token, quote: Token, pool: PoolRef) -> MarketSpec {
    MarketSpec {
        id: mid(id),
        base,
        quote,
        pool: Some(pool),
    }
}

#[test]
fn the_manifest_holds_each_field() {
    let manifest = Setup::new().manifest();
    assert_eq!(manifest.revision, 12);

    let mut ethereum = chain_spec("ethereum", ChainKind::Evm, Some(1), DataFee::None);
    ethereum.poll_secs = Some(12);
    let chains: Vec<ChainSpec> = manifest.chains.values().cloned().collect();
    assert_eq!(
        chains,
        [
            chain_spec("base", ChainKind::Evm, Some(8453), DataFee::OpStack),
            ethereum,
            chain_spec("solana", ChainKind::Solana, None, DataFee::None),
        ]
    );

    let ids: Vec<&str> = manifest.venues.keys().map(VenueId::as_str).collect();
    assert_eq!(
        ids,
        [
            "aerodrome-base",
            "kraken",
            "orca-solana",
            "uniswap-v3-base",
            "uniswap-v4-ethereum"
        ]
    );
    let venue = |id: &str| manifest.venues[&vid(id)].clone();

    // The exchange venue: its two markets in id order, their decimals the
    // market rows', Kraken's depth defaulted, no reconcile interval.
    let mut kraken = venue_spec(
        "kraken",
        Exchange::Kraken,
        None,
        &[],
        vec![
            MarketSpec {
                id: mid("kraken:ETH-USD"),
                base: tok("ETH", 8),
                quote: tok("USD", 4),
                pool: None,
            },
            MarketSpec {
                id: mid("kraken:EURC-USD"),
                base: tok("EURC", 6),
                quote: tok("USD", 4),
                pool: None,
            },
        ],
    );
    kraken.depth = Some(100);
    assert_eq!(venue("kraken"), kraken);

    // The Solana pool: decimals the token rows', reconcile defaulted to 60.
    let solana = |text: &str| Address::parse_solana(text).unwrap();
    let mut orca = venue_spec(
        "orca-solana",
        Exchange::Orca,
        Some("solana"),
        &[],
        vec![pool_market(
            ORCA_MARKET,
            tok("SOL", 9),
            tok("USDC", 6),
            PoolRef {
                address: solana(ORCA_POOL),
                base_token: solana(SOL_MINT),
                quote_token: solana(SOLANA_USDC),
                v4_key: None,
            },
        )],
    );
    orca.contracts
        .insert("program".to_owned(), solana(WHIRLPOOL_PROGRAM));
    orca.reconcile_secs = Some(60);
    assert_eq!(venue("orca-solana"), orca);

    // An EVM pool's own reconcile interval is kept.
    let base_pool = |id: &str, pool: &str| {
        pool_market(
            id,
            tok("EURC", 6),
            tok("USDC", 6),
            PoolRef {
                address: evm(pool),
                base_token: evm(BASE_EURC),
                quote_token: evm(BASE_USDC),
                v4_key: None,
            },
        )
    };
    let mut v3 = venue_spec(
        "uniswap-v3-base",
        Exchange::UniswapV3,
        Some("base"),
        &["factory", "quoter", "tick_lens"],
        vec![base_pool(V3_MARKET, V3_POOL)],
    );
    v3.reconcile_secs = Some(120);
    assert_eq!(venue("uniswap-v3-base"), v3);

    // An EVM pool's reconcile defaulted to 300; the v4 key set on v4 alone.
    let mut v4 = venue_spec(
        "uniswap-v4-ethereum",
        Exchange::UniswapV4,
        Some("ethereum"),
        &["pool_manager", "state_view", "quoter"],
        vec![pool_market(
            V4_MARKET,
            tok("ETH", 18),
            tok("USDC", 6),
            PoolRef {
                address: Address::parse_evm_word(V4_POOL).unwrap(),
                base_token: evm(NATIVE_ETH),
                quote_token: evm(ETH_USDC),
                v4_key: Some(V4Key {
                    fee: 500,
                    tick_spacing: 10,
                }),
            },
        )],
    );
    v4.reconcile_secs = Some(300);
    assert_eq!(venue("uniswap-v4-ethereum"), v4);

    let mut aerodrome = venue_spec(
        "aerodrome-base",
        Exchange::Aerodrome,
        Some("base"),
        &["factory", "quoter"],
        vec![base_pool(AERODROME_MARKET, AERODROME_POOL)],
    );
    aerodrome.reconcile_secs = Some(300);
    assert_eq!(venue("aerodrome-base"), aerodrome);

    // The fees sorted by venue, then market, the venue-wide one first,
    // each keeping its row's `created_at`.
    let hand = |market: Option<&str>, ppb: u32, at: u64| HandFee {
        venue: vid("kraken"),
        market: market.map(mid),
        taker: FeeRate::from_ppb(ppb).unwrap(),
        created_at: UnixMicros(at),
    };
    assert_eq!(
        manifest.fees,
        [
            hand(None, 2_600_000, 1_796_047_402_000_000),
            hand(Some("kraken:ETH-USD"), 1_000_000, MARKET_FEE_SET_AT)
        ]
    );

    // The retention rules sorted by venue, the rules with none first,
    // then by age.
    let rule = |venue: Option<&str>, after_days: u32, keep: Keep| RetentionRule {
        venue: venue.map(vid),
        after_days,
        keep,
    };
    assert_eq!(
        manifest.retention,
        [
            rule(None, 0, Keep::All),
            rule(None, 30, Keep::Cuts { every_secs: None }),
            rule(Some("kraken"), 0, Keep::All),
            rule(
                Some("kraken"),
                7,
                Keep::Cuts {
                    every_secs: Some(60)
                }
            ),
        ]
    );
    assert_eq!(manifest.left_out, []);
}

#[test]
fn an_older_binary_leaves_out_an_unknown_venues_rows() {
    let mut setup = Setup::new();
    let mut newdex = venue("newdex", None);
    newdex.active = false;
    setup.rows.venues.push(newdex);
    setup.rows.fees.push(fee("newdex", None, 1_000_000));
    setup
        .rows
        .retention
        .push(rule(Some("newdex"), 0, "all", None));
    let manifest = setup.manifest();
    assert_eq!(
        manifest.left_out,
        [
            LeftOut {
                table: Table::Fee,
                key: "newdex".to_owned(),
            },
            LeftOut {
                table: Table::Retention,
                key: "newdex/0".to_owned(),
            },
        ]
    );
    let named = |venue: &VenueId| venue.as_str() == "newdex";
    assert!(!manifest.fees.iter().any(|f| named(&f.venue)));
    assert!(!manifest
        .retention
        .iter()
        .any(|r| r.venue.as_ref().is_some_and(named)));

    // The same venue switched on with a market is refused.
    setup.venue("newdex").active = true;
    setup
        .rows
        .markets
        .push(decimals(market("newdex", "ETH", "USD", None), 8, 4));
    assert_eq!(
        setup.lines(),
        ["error: V9: venue newdex: exchange newdex is not one this binary knows"]
    );
}

#[test]
fn a_known_venue_off_keeps_its_fee_and_retention_rows() {
    let mut setup = Setup::new();
    setup.venue("kraken").active = false;
    let manifest = setup.manifest();
    assert!(!manifest.venues.contains_key(&vid("kraken")));
    assert_eq!(manifest.fees.len(), 2);
    let kraken_rules = manifest
        .retention
        .iter()
        .filter(|r| r.venue == Some(vid("kraken")))
        .count();
    assert_eq!(kraken_rules, 2);
    assert_eq!(manifest.left_out, []);
}

#[test]
fn no_rows_build_an_empty_manifest() {
    let rows = ManifestRows::default();
    assert_eq!(validate(&rows, &BTreeSet::new()), Ok(Manifest::for_test()));
}

#[test]
fn two_markets_with_one_id_are_refused_once_by_v1() {
    // There is no `V17`: two active markets on one venue with the same pair
    // and no address have the same id, which `V1` refuses.
    let mut setup = Setup::new();
    let again = setup.market("kraken:ETH-USD").clone();
    setup.rows.markets.push(again);
    assert_eq!(
        setup.lines(),
        ["error: V1: market kraken:ETH-USD: the id appears twice"]
    );
}

#[test]
fn the_contract_table_names_each_exchange() {
    let names: BTreeMap<Exchange, &[&str]> = Exchange::ALL
        .into_iter()
        .map(|exchange| (exchange, super::contract_names(exchange)))
        .collect();
    assert_eq!(
        names[&Exchange::UniswapV4],
        ["pool_manager", "state_view", "quoter"]
    );
    assert_eq!(names[&Exchange::Orca], ["program"]);
    assert!(names[&Exchange::Kraken].is_empty());
}
