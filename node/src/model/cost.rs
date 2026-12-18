//! What a quote is handed besides a market's state: the exchange's fee for
//! an exchange market, and what a transaction costs on an on-chain market's
//! chain (`docs/node/model.md`, "The model").

use std::collections::BTreeMap;
use std::sync::Arc;

use super::{Amount, AssetId, Exchange, FeeRounding, FeeToken, MarketId, UnixMicros, VenueFee};

impl Exchange {
    /// The token an exchange's fee is paid in and how it rounds; `None` for
    /// an on-chain kind, whose fee is in its pool's snapshot. No wildcard
    /// arm, so a new exchange does not compile until its terms are stated.
    pub fn fee_terms(&self) -> Option<(FeeToken, FeeRounding)> {
        match self {
            Exchange::Kraken => Some((FeeToken::Input, FeeRounding::Up)),
            Exchange::Coinbase => Some((FeeToken::Quote, FeeRounding::Up)),
            Exchange::Orca | Exchange::UniswapV3 | Exchange::UniswapV4 | Exchange::Aerodrome => {
                None
            }
        }
    }
}

/// The fee of each exchange market that has one. An on-chain market's fee
/// is in its snapshot, never here.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct FeeTable(BTreeMap<MarketId, VenueFee>);

impl FeeTable {
    pub fn get(&self, market: &MarketId) -> Option<VenueFee> {
        self.0.get(market).copied()
    }

    pub fn len(&self) -> usize {
        self.0.len()
    }
}

impl FromIterator<(MarketId, VenueFee)> for FeeTable {
    fn from_iter<I: IntoIterator<Item = (MarketId, VenueFee)>>(entries: I) -> Self {
        FeeTable(entries.into_iter().collect())
    }
}

/// What a transaction costs on an on-chain market's chain. `None` means
/// the part does not apply there: `chain_fee` is the chain's own charge
/// (gas on an EVM chain, the base fee plus the priority fee on Solana),
/// `tip` a payment to a block builder where one applies.
///
/// A part that applies but is not known is never written as `None`: a
/// writer publishes a market's `Costs` only once every part that applies
/// is known, and until then leaves the earlier entry, or none. That is a
/// rule on the writer; nothing here can check it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Costs {
    pub chain_fee: Option<Cost>,
    pub tip: Option<Cost>,
}

impl Costs {
    /// Both parts blank: what every exchange market's answer carries.
    pub const NONE: Costs = Costs {
        chain_fee: None,
        tip: None,
    };
}

/// One part of a transaction's cost, in the smallest unit of `asset`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Cost {
    pub asset: AssetId,
    pub decimals: u8,
    pub amount: Amount,
    pub source: CostSource,
    pub observed: UnixMicros,
}

/// Where a cost came from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CostSource {
    /// Computed from the chain's RPC.
    Chain,
    /// Read from a block-building service.
    Relay,
}

/// The costs of each on-chain market that has them.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ChainCosts(BTreeMap<MarketId, Costs>);

impl ChainCosts {
    pub fn get(&self, market: &MarketId) -> Option<&Costs> {
        self.0.get(market)
    }

    pub fn len(&self) -> usize {
        self.0.len()
    }

    /// These costs with `entries` replacing the markets they name.
    pub fn with(&self, entries: impl IntoIterator<Item = (MarketId, Costs)>) -> ChainCosts {
        let mut map = self.0.clone();
        map.extend(entries);
        ChainCosts(map)
    }

    /// These costs with only the markets `keep` accepts.
    pub fn retain(&self, mut keep: impl FnMut(&MarketId) -> bool) -> ChainCosts {
        ChainCosts(
            self.0
                .iter()
                .filter(|(market, _)| keep(market))
                .map(|(market, costs)| (market.clone(), costs.clone()))
                .collect(),
        )
    }
}

/// The costs a quote is handed: plain data, cheap to clone, never changed
/// once built. The cost board publishes a new one at each write.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct CostState {
    fees: Arc<FeeTable>,
    chain: Arc<ChainCosts>,
}

impl CostState {
    pub fn new(fees: Arc<FeeTable>, chain: Arc<ChainCosts>) -> CostState {
        CostState { fees, chain }
    }

    /// An exchange market's fee; `None` is what the quote reports as
    /// `FeeUnknown`.
    pub fn venue_fee(&self, market: &MarketId) -> Option<VenueFee> {
        self.fees.get(market)
    }

    /// An on-chain market's costs; `None` there is what the quote reports
    /// as `ChainCostUnknown`. An exchange market never asks.
    pub fn chain_costs(&self, market: &MarketId) -> Option<&Costs> {
        self.chain.get(market)
    }

    /// The fee part, shared with every state built from it.
    pub fn fees(&self) -> &Arc<FeeTable> {
        &self.fees
    }

    /// The chain part, shared with every state built from it.
    pub fn chain(&self) -> &Arc<ChainCosts> {
        &self.chain
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_exchanges_have_fee_terms() {
        for exchange in Exchange::ALL {
            let terms = exchange.fee_terms();
            match exchange {
                Exchange::Kraken => assert_eq!(terms, Some((FeeToken::Input, FeeRounding::Up))),
                Exchange::Coinbase => assert_eq!(terms, Some((FeeToken::Quote, FeeRounding::Up))),
                _ => assert_eq!(terms, None, "{exchange}"),
            }
        }
    }

    #[test]
    fn none_is_both_parts_blank() {
        assert_eq!(Costs::NONE.chain_fee, None);
        assert_eq!(Costs::NONE.tip, None);
    }
}
