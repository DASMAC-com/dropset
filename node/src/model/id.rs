//! The names the node gives an asset, a chain, an exchange, a venue and a
//! market (`docs/node/model.md`, "The model"). Each `parse` checks the text's
//! shape and nothing else: whether a name refers to a real row is the
//! manifest's check, not the type's.

use std::fmt;
use std::sync::Arc;

/// Whether `text` is `min` to `max` bytes, the first character passing
/// `first` and every other passing `rest`. Every predicate here accepts
/// ASCII only, so a passing text's bytes are its characters.
pub(crate) fn shaped(
    text: &str,
    min: usize,
    max: usize,
    first: fn(char) -> bool,
    rest: fn(char) -> bool,
) -> bool {
    let mut chars = text.chars();
    (min..=max).contains(&text.len()) && chars.next().is_some_and(first) && chars.all(rest)
}

pub(crate) fn is_letter(c: char) -> bool {
    c.is_ascii_alphabetic()
}

pub(crate) fn is_letter_or_digit(c: char) -> bool {
    c.is_ascii_alphanumeric()
}

pub(crate) fn is_lower(c: char) -> bool {
    c.is_ascii_lowercase()
}

pub(crate) fn is_lower_or_digit(c: char) -> bool {
    c.is_ascii_lowercase() || c.is_ascii_digit()
}

/// Implements `as_str` and `Display` for a name type holding its text.
macro_rules! text_id {
    ($name:ident) => {
        impl $name {
            pub fn as_str(&self) -> &str {
                &self.0
            }
        }

        impl fmt::Display for $name {
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str(&self.0)
            }
        }
    };
}

/// An asset's symbol: a letter, then 1 to 9 letters or digits, capitals
/// and lower case both kept as written (`EURC`, `tGBP`). Comparison is
/// exact, so `tGBP` and `TGBP` differ; that no two assets differ only by
/// capitals is the manifest's check across rows.
#[derive(Clone, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct AssetId(Arc<str>);

impl AssetId {
    pub fn parse(text: &str) -> Option<Self> {
        shaped(text, 2, 10, is_letter, is_letter_or_digit).then(|| Self(text.into()))
    }
}

text_id!(AssetId);

/// A chain's name: a lower-case letter, then 1 to 19 lower-case letters
/// or digits (`base`, `solana`).
#[derive(Clone, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct ChainName(Arc<str>);

impl ChainName {
    pub fn parse(text: &str) -> Option<Self> {
        shaped(text, 2, 20, is_lower, is_lower_or_digit).then(|| Self(text.into()))
    }
}

text_id!(ChainName);

/// The exchanges the node knows. Closed: a name it does not know is no
/// exchange, and there is no `Unknown`.
#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub enum Exchange {
    Kraken,
    Coinbase,
    Orca,
    UniswapV3,
    UniswapV4,
    Aerodrome,
}

impl Exchange {
    /// Every variant, which `VenueId::parse` walks.
    pub const ALL: [Exchange; 6] = [
        Self::Kraken,
        Self::Coinbase,
        Self::Orca,
        Self::UniswapV3,
        Self::UniswapV4,
        Self::Aerodrome,
    ];

    /// The manifest's spelling.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Kraken => "kraken",
            Self::Coinbase => "coinbase",
            Self::Orca => "orca",
            Self::UniswapV3 => "uniswap-v3",
            Self::UniswapV4 => "uniswap-v4",
            Self::Aerodrome => "aerodrome",
        }
    }

    pub fn from_name(name: &str) -> Option<Exchange> {
        Self::ALL
            .into_iter()
            .find(|exchange| exchange.as_str() == name)
    }
}

impl fmt::Display for Exchange {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// A venue: an exchange's name, or that name, a hyphen and a chain's
/// name (`kraken`, `aerodrome-base`). No exchange's name is another's
/// followed by a hyphen, so the text reads one way only.
#[derive(Clone, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct VenueId(Arc<str>);

impl VenueId {
    pub fn parse(text: &str) -> Option<Self> {
        let known =
            Exchange::ALL
                .into_iter()
                .any(|exchange| match text.strip_prefix(exchange.as_str()) {
                    Some("") => true,
                    Some(rest) => rest
                        .strip_prefix('-')
                        .is_some_and(|chain| ChainName::parse(chain).is_some()),
                    None => false,
                });
        known.then(|| Self(text.into()))
    }
}

text_id!(VenueId);

/// A market: a venue id, a colon, then either `BASE-QUOTE` (two asset
/// symbols) or a pool address of 32 to 66 letters and digits
/// (`coinbase:EURC-USDC`). Stable across restarts.
#[derive(Clone, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct MarketId(Arc<str>);

impl MarketId {
    pub fn parse(text: &str) -> Option<Self> {
        let (venue, rest) = text.split_once(':')?;
        VenueId::parse(venue)?;
        let pair = rest.split_once('-').is_some_and(|(base, quote)| {
            AssetId::parse(base).is_some() && AssetId::parse(quote).is_some()
        });
        let pool = shaped(rest, 32, 66, is_letter_or_digit, is_letter_or_digit);
        (pair || pool).then(|| Self(text.into()))
    }

    /// The venue the market is on: its text before the colon, which
    /// `parse` checked is a venue id.
    pub fn venue(&self) -> VenueId {
        let venue = self.0.split_once(':').map_or(&*self.0, |(venue, _)| venue);
        VenueId(venue.into())
    }
}

text_id!(MarketId);

/// An asset as one venue counts it. The type holds no range.
#[derive(Clone, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct Token {
    pub asset: AssetId,
    pub decimals: u8,
}

#[cfg(test)]
#[expect(clippy::unwrap_used, reason = "a test panics to fail")]
mod tests {
    use super::*;

    fn letters(n: usize) -> String {
        "a".repeat(n)
    }

    #[test]
    fn every_example_parses_and_prints_back() {
        for text in ["EURC", "tGBP", "cNGN", "USD"] {
            assert_eq!(AssetId::parse(text).unwrap().to_string(), text);
        }
        for text in ["base", "solana"] {
            assert_eq!(ChainName::parse(text).unwrap().as_str(), text);
        }
        for text in ["kraken", "aerodrome-base", "uniswap-v3-base"] {
            assert_eq!(VenueId::parse(text).unwrap().to_string(), text);
        }
        let pool = format!("orca-solana:{}", "Ab1".repeat(11));
        for text in ["coinbase:EURC-USDC", "kraken:tGBP-USD", pool.as_str()] {
            assert_eq!(MarketId::parse(text).unwrap().as_str(), text);
        }
    }

    #[test]
    fn asset_symbols_hold_their_edges() {
        assert!(AssetId::parse("A").is_none());
        assert!(AssetId::parse("Ab").is_some());
        assert!(AssetId::parse("A123456789").is_some());
        assert!(AssetId::parse("A1234567890").is_none());
        assert!(AssetId::parse("1AB").is_none());
        assert!(AssetId::parse("A-B").is_none());
        assert_ne!(AssetId::parse("tGBP"), AssetId::parse("TGBP"));
    }

    #[test]
    fn chain_names_hold_their_edges() {
        assert!(ChainName::parse("a").is_none());
        assert!(ChainName::parse("a1").is_some());
        assert!(ChainName::parse(&letters(20)).is_some());
        assert!(ChainName::parse(&letters(21)).is_none());
        assert!(ChainName::parse("1base").is_none());
        assert!(ChainName::parse("Base").is_none());
    }

    #[test]
    fn market_ids_hold_their_edges() {
        let pool = |n: usize| format!("orca:{}", "A".repeat(n));
        assert!(MarketId::parse(&pool(31)).is_none());
        assert!(MarketId::parse(&pool(32)).is_some());
        assert!(MarketId::parse(&pool(66)).is_some());
        assert!(MarketId::parse(&pool(67)).is_none());
        assert!(MarketId::parse("kraken:B-USD").is_none());
        assert!(MarketId::parse("kraken:BTC-A1234567890").is_none());
        assert!(MarketId::parse("kraken:BTC").is_none());
        assert!(MarketId::parse("kraken:BTC-USD-EUR").is_none());
        assert!(MarketId::parse("nowhere:BTC-USD").is_none());
        assert!(MarketId::parse("kraken-BTC-USD").is_none());
        assert!(MarketId::parse("Kraken:BTC-USD").is_none());
    }

    #[test]
    fn a_market_names_its_venue() {
        for (market, venue) in [
            ("kraken:tGBP-USD", "kraken"),
            ("uniswap-v3-base:EURC-USDC", "uniswap-v3-base"),
        ] {
            let market = MarketId::parse(market).unwrap();
            assert_eq!(market.venue(), VenueId::parse(venue).unwrap());
        }
    }

    #[test]
    fn no_exchange_name_is_another_followed_by_a_hyphen() {
        for a in Exchange::ALL {
            for b in Exchange::ALL {
                let prefix = format!("{}-", a.as_str());
                assert!(!b.as_str().starts_with(&prefix), "{a} prefixes {b}");
            }
        }
    }

    #[test]
    fn the_exchange_list_holds_every_variant_once() {
        // A match with no wildcard: a new variant fails to build here
        // until it is given the next index, and the list must then hold
        // it at that place, its length one past the last index.
        let index = |exchange: Exchange| match exchange {
            Exchange::Kraken => 0,
            Exchange::Coinbase => 1,
            Exchange::Orca => 2,
            Exchange::UniswapV3 => 3,
            Exchange::UniswapV4 => 4,
            Exchange::Aerodrome => 5,
        };
        assert_eq!(index(Exchange::Aerodrome) + 1, Exchange::ALL.len());
        for (place, exchange) in Exchange::ALL.into_iter().enumerate() {
            assert_eq!(index(exchange), place, "{exchange}");
            assert_eq!(Exchange::from_name(exchange.as_str()), Some(exchange));
            assert_eq!(exchange.to_string(), exchange.as_str());
        }
        assert_eq!(Exchange::from_name("nowhere"), None);
        assert_eq!(Exchange::from_name("Kraken"), None);
    }

    #[test]
    fn venue_ids_are_an_exchange_and_an_optional_chain() {
        assert!(VenueId::parse("kraken").is_some());
        assert!(VenueId::parse("uniswap-v3-base").is_some());
        assert!(VenueId::parse(&format!("kraken-{}", letters(20))).is_some());
        let too_long = format!("kraken-{}", letters(21));
        for text in [
            "kraken-",
            "nowhere",
            "nowhere-base",
            "Kraken",
            "kraken-b",
            "uniswap",
            too_long.as_str(),
        ] {
            assert!(VenueId::parse(text).is_none(), "{text}");
        }
    }

    #[test]
    fn a_token_is_an_asset_and_its_decimals() {
        let token = Token {
            asset: AssetId::parse("USDC").unwrap(),
            decimals: 6,
        };
        assert_eq!((token.asset.as_str(), token.decimals), ("USDC", 6));
    }
}
