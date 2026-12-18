//! The checked manifest the running node holds in memory: built once at
//! start and again at each reload, never changed in place and never
//! written back (`docs/node/manifest.md`, "The manifest in memory").

use std::collections::BTreeMap;
use std::fmt;

use super::Address;
use crate::logger::Line;
use crate::model::{AssetId, ChainName, Exchange, FeeRate, MarketId, Token, UnixMicros, VenueId};
use crate::records::queue::VenueKind;

/// One revision of the manifest, shared as `Arc<Manifest>`. `chains` and
/// `venues` hold only what a switched-on market leads to; `fees` and
/// `retention` are sorted by venue, then by market or by age.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Manifest {
    pub revision: u64,
    pub chains: BTreeMap<ChainName, ChainSpec>,
    pub venues: BTreeMap<VenueId, VenueSpec>,
    pub fees: Vec<HandFee>,
    pub retention: Vec<RetentionRule>,
    /// The fee and retention rows dropped because their venue's exchange
    /// is one this binary does not know, for the caller to log.
    pub left_out: Vec<LeftOut>,
}

/// A row dropped from the manifest: its table and its key.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LeftOut {
    pub table: Table,
    pub key: String,
}

/// The seven manifest tables, in their order.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Table {
    Asset,
    Chain,
    Token,
    Venue,
    Market,
    Fee,
    Retention,
}

impl Table {
    /// The seven, in validation's order.
    pub const ALL: [Table; 7] = [
        Table::Asset,
        Table::Chain,
        Table::Token,
        Table::Venue,
        Table::Market,
        Table::Fee,
        Table::Retention,
    ];

    /// The table a name without `manifest_` names.
    pub fn from_name(name: &str) -> Option<Table> {
        Table::ALL.into_iter().find(|table| table.as_str() == name)
    }

    /// The table's name without `manifest_`.
    pub fn as_str(self) -> &'static str {
        match self {
            Table::Asset => "asset",
            Table::Chain => "chain",
            Table::Token => "token",
            Table::Venue => "venue",
            Table::Market => "market",
            Table::Fee => "fee",
            Table::Retention => "retention",
        }
    }
}

impl fmt::Display for Table {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// A chain a switched-on market is on.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ChainSpec {
    pub name: ChainName,
    pub kind: ChainKind,
    pub chain_id: Option<u64>,
    pub confirmations: u32,
    pub undo_depth: u32,
    /// Unset stays unset: the default is the EVM client's.
    pub poll_secs: Option<u32>,
    pub data_fee: DataFee,
    pub gas_asset: AssetId,
}

/// The kind of chain, which picks the client that reads it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ChainKind {
    Evm,
    Solana,
}

/// The fee a chain charges for a transaction's data, beside its gas.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DataFee {
    None,
    OpStack,
}

/// Everything one adapter is given, the defaults already applied by
/// validation.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct VenueSpec {
    pub id: VenueId,
    pub exchange: Exchange,
    pub chain: Option<ChainName>,
    pub contracts: BTreeMap<String, Address>,
    pub depth: Option<u32>,
    pub reconcile_secs: Option<u32>,
    /// The markets that are on, in id order; never empty.
    pub markets: Vec<MarketSpec>,
}

/// One switched-on market. On an exchange its two decimals are the market
/// row's; on a pool they are the token rows', and `pool` is set.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MarketSpec {
    pub id: MarketId,
    pub base: Token,
    pub quote: Token,
    pub pool: Option<PoolRef>,
}

/// A pool market's addresses.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PoolRef {
    pub address: Address,
    pub base_token: Address,
    pub quote_token: Address,
    /// Set on `uniswap-v4` and nowhere else.
    pub v4_key: Option<V4Key>,
}

/// The parts of a Uniswap v4 pool's key besides its tokens. `fee` is the
/// pool's identity, in millionths, and stays a plain number, not a
/// `FeeRate`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct V4Key {
    pub fee: u32,
    pub tick_spacing: i32,
}

/// A taker fee set by hand, for a whole venue or one of its markets.
/// `created_at` is its row's: when it was set, a setting's `observed`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HandFee {
    pub venue: VenueId,
    pub market: Option<MarketId>,
    pub taker: FeeRate,
    pub created_at: UnixMicros,
}

/// How long a venue's records are kept whole, for one venue or, with no
/// venue, for every venue with no rule of its own.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RetentionRule {
    pub venue: Option<VenueId>,
    pub after_days: u32,
    pub keep: Keep,
}

/// What is kept of a record once its rule's age is reached.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Keep {
    All,
    Cuts { every_secs: Option<u32> },
    None,
}

impl Manifest {
    /// An empty manifest at revision 0: the manifest topic's value until
    /// the first load publishes.
    pub fn empty() -> Manifest {
        Manifest {
            revision: 0,
            chains: BTreeMap::new(),
            venues: BTreeMap::new(),
            fees: Vec::new(),
            retention: Vec::new(),
            left_out: Vec::new(),
        }
    }

    /// The empty manifest. With the public fields, a test builds any
    /// manifest from it directly, with no rows and no database.
    #[cfg(test)]
    pub fn for_test() -> Manifest {
        Manifest::empty()
    }

    /// The kind of a venue the manifest lists: a chain venue has a chain.
    pub fn venue_kind(&self, venue: &VenueId) -> Option<VenueKind> {
        self.venues.get(venue).map(|spec| match spec.chain {
            Some(_) => VenueKind::Chain,
            None => VenueKind::Exchange,
        })
    }

    /// The market's own hand fee if it has one, else its venue's, else
    /// `None`: the fee is then read from the exchange.
    pub fn hand_fee(&self, market: &MarketId) -> Option<&HandFee> {
        let venue = market.venue();
        let own = self
            .fees
            .iter()
            .find(|fee| fee.market.as_ref() == Some(market));
        let venue_wide = || {
            self.fees
                .iter()
                .find(|fee| fee.market.is_none() && fee.venue == venue)
        };
        own.or_else(venue_wide)
    }

    /// Whether the venue's raw messages are recorded. The rules that apply
    /// are the venue's own if it has any, else those with no venue; false
    /// when one of them, at 0 days, keeps less than everything.
    // Scaffolding: no ingest task asks it yet; the first one removes this.
    #[cfg_attr(not(test), expect(dead_code, reason = "asked by the ingest tasks"))]
    pub fn records_raw(&self, venue: &VenueId) -> bool {
        let own = |rule: &&RetentionRule| rule.venue.as_ref() == Some(venue);
        let applies: Vec<&RetentionRule> = if self.retention.iter().any(|rule| own(&rule)) {
            self.retention.iter().filter(own).collect()
        } else {
            self.retention
                .iter()
                .filter(|rule| rule.venue.is_none())
                .collect()
        };
        !applies
            .iter()
            .any(|rule| rule.after_days == 0 && rule.keep != Keep::All)
    }

    /// The lines that say what was loaded, in order: one `manifest row left
    /// out` per row dropped, one `market` per switched-on market in id
    /// order, then `manifest loaded`. Printing them is the caller's.
    pub fn log_lines(&self) -> Vec<Line> {
        let count = |n: usize| u64::try_from(n).unwrap_or(u64::MAX);
        let mut markets: Vec<&MarketSpec> = self
            .venues
            .values()
            .flat_map(|venue| &venue.markets)
            .collect();
        markets.sort_by(|a, b| a.id.cmp(&b.id));
        let left_out = self.left_out.iter().map(|row| Line::ManifestRowLeftOut {
            table: row.table.as_str(),
            key: row.key.clone(),
        });
        let market_lines = markets.iter().map(|market| Line::Market {
            id: market.id.to_string(),
            base_decimals: market.base.decimals,
            quote_decimals: market.quote.decimals,
            address: market.pool.as_ref().map(|pool| pool.address.to_string()),
        });
        let loaded = Line::ManifestLoaded {
            rev: self.revision,
            chains: count(self.chains.len()),
            venues: count(self.venues.len()),
            markets: count(markets.len()),
        };
        left_out
            .chain(market_lines)
            .chain(std::iter::once(loaded))
            .collect()
    }
}

#[cfg(test)]
#[allow(
    clippy::indexing_slicing,
    clippy::unwrap_used,
    reason = "a test panics to fail"
)]
mod tests {
    use super::*;
    use std::time::{Duration, UNIX_EPOCH};

    use crate::logger::{render, Level};

    fn venue(text: &str) -> VenueId {
        VenueId::parse(text).unwrap()
    }

    fn market(text: &str) -> MarketId {
        MarketId::parse(text).unwrap()
    }

    fn fee(ppb: u32) -> FeeRate {
        FeeRate::from_ppb(ppb).unwrap()
    }

    fn token(asset: &str, decimals: u8) -> Token {
        Token {
            asset: AssetId::parse(asset).unwrap(),
            decimals,
        }
    }

    fn hand(venue_id: &str, market_id: Option<&str>, ppb: u32) -> HandFee {
        HandFee {
            venue: venue(venue_id),
            market: market_id.map(market),
            taker: fee(ppb),
            created_at: UnixMicros(u64::from(ppb)),
        }
    }

    fn rule(venue_id: Option<&str>, after_days: u32, keep: Keep) -> RetentionRule {
        RetentionRule {
            venue: venue_id.map(venue),
            after_days,
            keep,
        }
    }

    #[test]
    fn a_tables_name_drops_the_prefix() {
        let names = [
            Table::Asset,
            Table::Chain,
            Table::Token,
            Table::Venue,
            Table::Market,
            Table::Fee,
            Table::Retention,
        ]
        .map(|table| table.to_string());
        let expected = [
            "asset",
            "chain",
            "token",
            "venue",
            "market",
            "fee",
            "retention",
        ];
        assert_eq!(names, expected);
    }

    #[test]
    fn a_markets_own_fee_wins_over_its_venues() {
        let mut manifest = Manifest::for_test();
        manifest.fees = vec![
            hand("kraken", None, 2_600_000),
            hand("kraken", Some("kraken:tGBP-USD"), 1_000_000),
        ];
        assert_eq!(
            manifest.hand_fee(&market("kraken:tGBP-USD")),
            Some(&manifest.fees[1])
        );
        assert_eq!(
            manifest.hand_fee(&market("kraken:EURC-USD")),
            Some(&manifest.fees[0])
        );
        assert_eq!(manifest.hand_fee(&market("coinbase:EURC-USDC")), None);
        // Another market's own fee is not its venue's.
        manifest.fees = vec![hand("kraken", Some("kraken:tGBP-USD"), 1_000_000)];
        assert_eq!(manifest.hand_fee(&market("kraken:EURC-USD")), None);
    }

    #[test]
    fn records_raw_follows_the_rules_that_apply() {
        let kraken = venue("kraken");
        let mut manifest = Manifest::for_test();
        assert!(manifest.records_raw(&kraken), "no rules at all");

        manifest.retention = vec![rule(
            Some("kraken"),
            0,
            Keep::Cuts {
                every_secs: Some(60),
            },
        )];
        assert!(!manifest.records_raw(&kraken), "its own rule at 0 days");
        assert!(manifest.records_raw(&venue("coinbase")), "another's rule");

        manifest.retention = vec![
            rule(Some("kraken"), 0, Keep::All),
            rule(None, 0, Keep::None),
        ];
        assert!(manifest.records_raw(&kraken), "its own rules win");
        assert!(!manifest.records_raw(&venue("coinbase")), "no own rules");

        manifest.retention = vec![rule(None, 7, Keep::None)];
        assert!(manifest.records_raw(&kraken), "a rule at 7 days only");
    }

    /// A manifest with one row left out, an exchange market and a pool
    /// market whose ids sort apart from their venues.
    fn loaded() -> Manifest {
        let kraken = venue("kraken");
        let aerodrome = venue("aerodrome-base");
        let base = ChainName::parse("base").unwrap();
        let pool = Address::parse_evm("0xcdac0d6c6c59727a65f871236188350531885c43").unwrap();
        let usdc = Address::parse_evm("0x833589fcd6edb6e08f4c7c32d4f71b54bda02913").unwrap();
        let eurc = Address::parse_evm("0x60a3e35cc302bfa44cb288bc5a4f316fdb1adb42").unwrap();
        let mut manifest = Manifest::for_test();
        manifest.revision = 41;
        manifest.left_out = vec![LeftOut {
            table: Table::Fee,
            key: "nowhere".to_owned(),
        }];
        manifest.chains.insert(
            base.clone(),
            ChainSpec {
                name: base.clone(),
                kind: ChainKind::Evm,
                chain_id: Some(8453),
                confirmations: 3,
                undo_depth: 64,
                poll_secs: None,
                data_fee: DataFee::OpStack,
                gas_asset: AssetId::parse("ETH").unwrap(),
            },
        );
        manifest.venues.insert(
            aerodrome.clone(),
            VenueSpec {
                id: aerodrome,
                exchange: Exchange::Aerodrome,
                chain: Some(base),
                contracts: BTreeMap::new(),
                depth: None,
                reconcile_secs: None,
                markets: vec![MarketSpec {
                    id: market("aerodrome-base:EURC-USDC"),
                    base: token("EURC", 6),
                    quote: token("USDC", 6),
                    pool: Some(PoolRef {
                        address: pool,
                        base_token: eurc,
                        quote_token: usdc,
                        v4_key: None,
                    }),
                }],
            },
        );
        manifest.venues.insert(
            kraken.clone(),
            VenueSpec {
                id: kraken,
                exchange: Exchange::Kraken,
                chain: None,
                contracts: BTreeMap::new(),
                depth: Some(10),
                reconcile_secs: Some(300),
                markets: vec![MarketSpec {
                    id: market("kraken:tGBP-USD"),
                    base: token("tGBP", 8),
                    quote: token("USD", 4),
                    pool: None,
                }],
            },
        );
        manifest
    }

    #[test]
    fn the_lines_come_left_out_then_markets_then_loaded() {
        let lines = loaded().log_lines();
        let expected = vec![
            Line::ManifestRowLeftOut {
                table: "fee",
                key: "nowhere".to_owned(),
            },
            Line::Market {
                id: "aerodrome-base:EURC-USDC".to_owned(),
                base_decimals: 6,
                quote_decimals: 6,
                address: Some("0xcdac0d6c6c59727a65f871236188350531885c43".to_owned()),
            },
            Line::Market {
                id: "kraken:tGBP-USD".to_owned(),
                base_decimals: 8,
                quote_decimals: 4,
                address: None,
            },
            Line::ManifestLoaded {
                rev: 41,
                chains: 1,
                venues: 2,
                markets: 2,
            },
        ];
        assert_eq!(lines, expected);
        let levels: Vec<Level> = lines.iter().map(Line::level).collect();
        assert_eq!(levels, [Level::Warn, Level::Info, Level::Info, Level::Info]);
    }

    #[test]
    fn the_lines_print_as_their_fixtures() {
        // The fixtures' clock, 2026-11-30T14:03:22.123456Z.
        let at = UNIX_EPOCH + Duration::new(1_796_047_402, 123_456_000);
        let printed: Vec<String> = loaded()
            .log_lines()
            .iter()
            .map(|line| render(line, at))
            .collect();
        let left_out = include_str!("../logger/fixtures/manifest_row_left_out.jsonl");
        let markets = include_str!("../logger/fixtures/market.jsonl");
        assert_eq!(printed[0], left_out);
        assert_eq!(printed[1..3].concat(), markets);
        // The fixture's own counts are another manifest's; the shape is
        // the same.
        assert_eq!(
            printed[3],
            "{\"ts\":\"2026-11-30T14:03:22.123456Z\",\"level\":\"info\",\
             \"msg\":\"manifest loaded\",\"rev\":41,\"chains\":1,\"venues\":2,\
             \"markets\":2}\n"
        );
    }

    #[test]
    fn markets_print_in_id_order_across_venues() {
        // `kraken-base:…` sorts before `kraken:…` though its venue sorts
        // after: the order is the markets' ids, not the venues'.
        let mut manifest = loaded();
        let mut second = manifest.venues[&venue("kraken")].clone();
        second.id = venue("kraken-base");
        second.markets[0].id = market("kraken-base:tGBP-USD");
        manifest.venues.insert(second.id.clone(), second);
        let ids: Vec<String> = manifest
            .log_lines()
            .into_iter()
            .filter_map(|line| match line {
                Line::Market { id, .. } => Some(id),
                _ => None,
            })
            .collect();
        assert_eq!(
            ids,
            [
                "aerodrome-base:EURC-USDC",
                "kraken-base:tGBP-USD",
                "kraken:tGBP-USD"
            ]
        );
    }

    #[test]
    fn an_empty_manifest_loads_at_warn() {
        let lines = Manifest::for_test().log_lines();
        assert_eq!(
            lines,
            [Line::ManifestLoaded {
                rev: 0,
                chains: 0,
                venues: 0,
                markets: 0,
            }]
        );
        assert_eq!(lines[0].level(), Level::Warn);
    }
}
