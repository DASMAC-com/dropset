//! The manifest built from rows both passes found no fault in, the
//! defaults applied (`docs/node/manifest.md`, "The manifest rows"). Every
//! conversion here is one a rule already guarantees, so none fails on
//! such rows; each is still checked, since nothing here may panic.

use std::collections::btree_map::Entry;
use std::collections::BTreeMap;

use super::on::{chain_kind, data_fee, parse_address, Lookup};
use crate::manifest::rows::{ChainRow, FeeRow, ManifestRows, MarketRow, RetentionRow, VenueRow};
use crate::manifest::{
    ChainKind, ChainSpec, HandFee, Keep, LeftOut, Manifest, MarketSpec, PoolRef, RetentionRule,
    Table, V4Key, VenueSpec,
};
use crate::model::{AssetId, ChainName, Exchange, FeeRate, MarketId, Token, VenueId};

/// Kraken's book depth when its row states none.
const KRAKEN_DEPTH: u32 = 100;

/// Orca's reconcile interval when its row states none.
const ORCA_RECONCILE_SECS: u32 = 60;

/// An EVM pool's reconcile interval when its row states none.
const EVM_RECONCILE_SECS: u32 = 300;

/// `Some(None)` when `value` is unset, `None` when it is set and does
/// not convert.
fn set<A, B>(value: Option<A>, convert: impl FnOnce(A) -> Option<B>) -> Option<Option<B>> {
    match value {
        Some(value) => convert(value).map(Some),
        None => Some(None),
    }
}

fn unsigned(value: i32) -> Option<u32> {
    u32::try_from(value).ok()
}

/// The manifest of rows that broke no rule; `None` only when a rule that
/// should have refused them did not.
pub(super) fn build(rows: &ManifestRows) -> Option<Manifest> {
    let look = Lookup::new(rows);
    let mut on: Vec<(&MarketRow, &VenueRow)> = look.on_markets(rows).collect();
    on.sort_by(|(a, _), (b, _)| a.id.cmp(&b.id));
    let mut chains = BTreeMap::new();
    let mut venues: BTreeMap<VenueId, VenueSpec> = BTreeMap::new();
    for (m, v) in on {
        let exchange = Exchange::from_name(&v.exchange)?;
        let chain = set(v.chain.as_deref(), |name| look.chains.get(name).copied())?;
        let kind = set(chain, |c| chain_kind(&c.kind))?;
        if let Some(c) = chain {
            let name = ChainName::parse(&c.name)?;
            if let Entry::Vacant(slot) = chains.entry(name) {
                slot.insert(chain_spec(c)?);
            }
        }
        let spec = market_spec(m, exchange, chain.zip(kind), &look)?;
        let venue = match venues.entry(VenueId::parse(&v.name)?) {
            Entry::Vacant(slot) => slot.insert(venue_spec(v, exchange, kind)?),
            Entry::Occupied(slot) => slot.into_mut(),
        };
        venue.markets.push(spec);
    }
    let (known_fees, unknown_fees): (Vec<&FeeRow>, Vec<&FeeRow>) =
        rows.fees.iter().partition(|f| look.known(&f.venue));
    let (known_rules, unknown_rules): (Vec<&RetentionRow>, Vec<&RetentionRow>) = rows
        .retention
        .iter()
        .partition(|r| r.venue.as_deref().is_none_or(|venue| look.known(venue)));
    let mut fees = known_fees
        .into_iter()
        .map(hand_fee)
        .collect::<Option<Vec<HandFee>>>()?;
    fees.sort_by(|a, b| (&a.venue, &a.market).cmp(&(&b.venue, &b.market)));
    let mut retention = known_rules
        .into_iter()
        .map(retention_rule)
        .collect::<Option<Vec<RetentionRule>>>()?;
    retention.sort_by(|a, b| (&a.venue, a.after_days).cmp(&(&b.venue, b.after_days)));
    let left = |table: Table, key: String| LeftOut { table, key };
    let mut left_out: Vec<LeftOut> = unknown_fees
        .into_iter()
        .map(|f| left(Table::Fee, f.key()))
        .chain(
            unknown_rules
                .into_iter()
                .map(|r| left(Table::Retention, r.key())),
        )
        .collect();
    left_out.sort_by(|a, b| (a.table, &a.key).cmp(&(b.table, &b.key)));
    Some(Manifest {
        revision: rows.revision,
        chains,
        venues,
        fees,
        retention,
        left_out,
    })
}

fn chain_spec(c: &ChainRow) -> Option<ChainSpec> {
    Some(ChainSpec {
        name: ChainName::parse(&c.name)?,
        kind: chain_kind(&c.kind)?,
        chain_id: set(c.chain_id, |id| u64::try_from(id).ok())?,
        confirmations: unsigned(c.confirmations)?,
        undo_depth: unsigned(c.undo_depth)?,
        poll_secs: set(c.poll_secs, unsigned)?,
        data_fee: data_fee(&c.data_fee)?,
        gas_asset: AssetId::parse(&c.gas_asset)?,
    })
}

/// A venue with its defaults applied and no market yet.
fn venue_spec(v: &VenueRow, exchange: Exchange, kind: Option<ChainKind>) -> Option<VenueSpec> {
    let contracts = v
        .contracts
        .iter()
        .map(|(name, text)| Some((name.clone(), parse_address(kind?, false, text)?)))
        .collect::<Option<BTreeMap<_, _>>>()?;
    let depth = (exchange == Exchange::Kraken).then_some(KRAKEN_DEPTH);
    let reconcile_secs = match (exchange, kind) {
        (Exchange::Orca, _) => Some(ORCA_RECONCILE_SECS),
        (_, Some(ChainKind::Evm)) => Some(EVM_RECONCILE_SECS),
        _ => None,
    };
    Some(VenueSpec {
        id: VenueId::parse(&v.name)?,
        exchange,
        chain: set(v.chain.as_deref(), ChainName::parse)?,
        contracts,
        depth: set(v.depth, unsigned)?.or(depth),
        reconcile_secs: set(v.reconcile_secs, unsigned)?.or(reconcile_secs),
        markets: Vec::new(),
    })
}

/// A market: on an exchange its decimals are its own; on a pool, on
/// `chain`, they and the token addresses are the token rows'.
fn market_spec(
    m: &MarketRow,
    exchange: Exchange,
    chain: Option<(&ChainRow, ChainKind)>,
    look: &Lookup<'_>,
) -> Option<MarketSpec> {
    let token = |asset: &str, decimals: i16| {
        Some(Token {
            asset: AssetId::parse(asset)?,
            decimals: u8::try_from(decimals).ok()?,
        })
    };
    let (base, quote, pool) = match chain {
        None => (
            token(&m.base, m.base_decimals?)?,
            token(&m.quote, m.quote_decimals?)?,
            None,
        ),
        Some((c, kind)) => {
            let base = look.token(&m.base, &c.name)?;
            let quote = look.token(&m.quote, &c.name)?;
            let v4 = exchange == Exchange::UniswapV4;
            let v4_key = if v4 {
                Some(V4Key {
                    fee: unsigned(m.key_fee?)?,
                    tick_spacing: m.key_tick_spacing?,
                })
            } else {
                None
            };
            let pool = PoolRef {
                address: parse_address(kind, v4, m.address.as_deref()?)?,
                base_token: parse_address(kind, false, &base.address)?,
                quote_token: parse_address(kind, false, &quote.address)?,
                v4_key,
            };
            (
                token(&m.base, base.decimals)?,
                token(&m.quote, quote.decimals)?,
                Some(pool),
            )
        }
    };
    Some(MarketSpec {
        id: MarketId::parse(&m.id)?,
        base,
        quote,
        pool,
    })
}

fn hand_fee(f: &FeeRow) -> Option<HandFee> {
    Some(HandFee {
        venue: VenueId::parse(&f.venue)?,
        market: set(f.market.as_deref(), MarketId::parse)?,
        taker: FeeRate::from_ppb(unsigned(f.taker_ppb)?)?,
        created_at: f.created_at,
    })
}

fn retention_rule(r: &RetentionRow) -> Option<RetentionRule> {
    let keep = match r.keep.as_str() {
        "all" => Keep::All,
        "cuts" => Keep::Cuts {
            every_secs: set(r.cuts_every_secs, unsigned)?,
        },
        "none" => Keep::None,
        _ => return None,
    };
    Some(RetentionRule {
        venue: set(r.venue.as_deref(), VenueId::parse)?,
        after_days: unsigned(r.after_days)?,
        keep,
    })
}
