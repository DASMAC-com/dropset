//! The board itself: the current `CostState`, the inputs the fee table is
//! worked out from, and the writers.

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use crate::manifest::Manifest;
use crate::model::{
    CostState, Costs, Exchange, FeeRate, FeeSource, FeeTable, MarketId, UnixMicros, VenueFee,
};

/// One fee read for one market: the rate and when it was read. The board
/// adds the rest of the `VenueFee`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FeeReading {
    pub rate: FeeRate,
    pub observed: UnixMicros,
}

/// Holds the current `Arc<CostState>`. Each fee or chain writer replaces
/// one part and publishes a new state sharing the other part's `Arc`, and
/// `set_manifest` rebuilds both, so a reader never sees a half-written
/// state and a state already handed out never changes.
#[derive(Debug, Default)]
pub struct CostBoard {
    inner: Mutex<Inner>,
}

/// Everything behind the one lock: the fee inputs, the current state and
/// the count of dropped writes.
#[derive(Debug, Default)]
struct Inner {
    inputs: Inputs,
    current: Arc<CostState>,
    dropped: u64,
}

/// What the fee table is worked out from.
#[derive(Debug, Default)]
struct Inputs {
    /// The manifest's revision, for its hand fees and the time each was
    /// set: the `observed` of a setting.
    manifest: Option<Arc<Manifest>>,
    /// Each listed market's exchange.
    listed: BTreeMap<MarketId, Exchange>,
    /// The last reading per market from the exchange in this run.
    venue: BTreeMap<MarketId, FeeReading>,
    /// The reading per market stored from an earlier run.
    stored: BTreeMap<MarketId, FeeReading>,
}

impl CostBoard {
    pub fn new() -> CostBoard {
        CostBoard::default()
    }

    /// The current state; a write after this call does not change it.
    pub fn current(&self) -> Arc<CostState> {
        Arc::clone(&self.lock().current)
    }

    /// How many writes named a market the manifest does not list, or of
    /// the wrong kind, and were dropped.
    pub fn dropped_writes(&self) -> u64 {
        self.lock().dropped
    }

    /// The manifest loader's write, at load and at every reload. A hand
    /// fee's `observed` is its row's `created_at`, so no clock is read.
    /// Every entry and kept reading of a market no longer listed is
    /// dropped, and the fee table is worked out again.
    pub fn set_manifest(&self, manifest: Arc<Manifest>) {
        let mut inner = self.lock();
        let listed: BTreeMap<MarketId, Exchange> = manifest
            .venues
            .values()
            .flat_map(|venue| {
                venue
                    .markets
                    .iter()
                    .map(|market| (market.id.clone(), venue.exchange))
            })
            .collect();
        let inputs = &mut inner.inputs;
        inputs.venue.retain(|market, _| listed.contains_key(market));
        inputs
            .stored
            .retain(|market, _| listed.contains_key(market));
        inputs.listed = listed;
        inputs.manifest = Some(manifest);
        let fees = Arc::new(fee_table(&inner.inputs));
        let chain = Arc::new(
            inner
                .current
                .chain()
                .retain(|market| is_on_chain(&inner.inputs.listed, market)),
        );
        inner.current = Arc::new(CostState::new(fees, chain));
    }

    /// A fee task's write, after a good read from the exchange.
    pub fn set_venue_fees(&self, readings: impl IntoIterator<Item = (MarketId, FeeReading)>) {
        self.set_fees(readings, |inputs| &mut inputs.venue);
    }

    /// The stored read's write: each market's reading from an earlier run.
    /// Like every write it keeps listed markets only, so it must follow the
    /// first `set_manifest`, and a market a later reload newly lists has no
    /// stored reading until the stored read runs again.
    pub fn set_stored_fees(&self, readings: impl IntoIterator<Item = (MarketId, FeeReading)>) {
        self.set_fees(readings, |inputs| &mut inputs.stored);
    }

    /// A chain task's write. Each entry replaces its market's costs and
    /// every other market's are left as they were. A writer hands in a
    /// market's `Costs` only once every part that applies there is known:
    /// a `None` part means it does not apply, never that it is not known
    /// yet, and the board cannot tell the two apart.
    pub fn set_chain_costs(&self, entries: impl IntoIterator<Item = (MarketId, Costs)>) {
        let mut inner = self.lock();
        let mut kept = Vec::new();
        for (market, costs) in entries {
            if is_on_chain(&inner.inputs.listed, &market) {
                kept.push((market, costs));
            } else {
                inner.dropped = inner.dropped.saturating_add(1);
            }
        }
        let chain = Arc::new(inner.current.chain().with(kept));
        let fees = Arc::clone(inner.current.fees());
        inner.current = Arc::new(CostState::new(fees, chain));
    }

    /// Replaces the readings of the markets named in the store `pick`
    /// chooses, then works the fee table out again.
    fn set_fees(
        &self,
        readings: impl IntoIterator<Item = (MarketId, FeeReading)>,
        pick: impl Fn(&mut Inputs) -> &mut BTreeMap<MarketId, FeeReading>,
    ) {
        let mut inner = self.lock();
        let mut dropped = 0_u64;
        for (market, reading) in readings {
            let is_exchange = inner
                .inputs
                .listed
                .get(&market)
                .is_some_and(|exchange| exchange.fee_terms().is_some());
            if is_exchange {
                pick(&mut inner.inputs).insert(market, reading);
            } else {
                dropped = dropped.saturating_add(1);
            }
        }
        inner.dropped = inner.dropped.saturating_add(dropped);
        let fees = Arc::new(fee_table(&inner.inputs));
        let chain = Arc::clone(inner.current.chain());
        inner.current = Arc::new(CostState::new(fees, chain));
    }

    /// The lock, recovered if a holder panicked: every write leaves the
    /// state whole before it can panic, so a poisoned lock holds no half.
    fn lock(&self) -> MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// Whether `market` is listed on an on-chain kind.
fn is_on_chain(listed: &BTreeMap<MarketId, Exchange>, market: &MarketId) -> bool {
    listed
        .get(market)
        .is_some_and(|exchange| exchange.fee_terms().is_none())
}

/// The fee table: for each listed exchange market, the first of its hand
/// fee (the market's own row, else its venue's), the exchange's last
/// reading in this run, and the stored reading. No clock and no I/O.
fn fee_table(inputs: &Inputs) -> FeeTable {
    inputs
        .listed
        .iter()
        .filter_map(|(market, exchange)| {
            let (paid_in, rounds) = exchange.fee_terms()?;
            let fee = |rate, source, observed| VenueFee {
                rate,
                paid_in,
                rounds,
                source,
                observed,
            };
            let setting = inputs.manifest.as_ref().and_then(|manifest| {
                let hand = manifest.hand_fee(market)?;
                Some(fee(hand.taker, FeeSource::Setting, hand.created_at))
            });
            let reading = |store: &BTreeMap<MarketId, FeeReading>, source| {
                store
                    .get(market)
                    .map(|reading| fee(reading.rate, source, reading.observed))
            };
            setting
                .or_else(|| reading(&inputs.venue, FeeSource::Venue))
                .or_else(|| reading(&inputs.stored, FeeSource::Stored))
                .map(|venue_fee| (market.clone(), venue_fee))
        })
        .collect()
}

#[cfg(test)]
#[expect(clippy::unwrap_used, reason = "a test panics to fail")]
mod tests {
    use std::thread;

    use super::*;
    use crate::manifest::{HandFee, MarketSpec, VenueSpec};
    use crate::model::{Amount, AssetId, Cost, CostSource, FeeRounding, FeeToken, Token, VenueId};

    const KRAKEN: &str = "kraken:BTC-USD";
    const COINBASE: &str = "coinbase:EURC-USDC";
    const POOL: &str = "orca:So11111111111111111111111111111111111111112";

    fn market(id: &str) -> MarketId {
        MarketId::parse(id).unwrap()
    }

    fn rate(ppb: u32) -> FeeRate {
        FeeRate::from_ppb(ppb).unwrap()
    }

    fn reading(ppb: u32, at: u64) -> FeeReading {
        FeeReading {
            rate: rate(ppb),
            observed: UnixMicros(at),
        }
    }

    fn token(symbol: &str) -> Token {
        Token {
            asset: AssetId::parse(symbol).unwrap(),
            decimals: 6,
        }
    }

    fn venue(name: &str, exchange: Exchange, ids: &[&str]) -> VenueSpec {
        VenueSpec {
            id: VenueId::parse(name).unwrap(),
            exchange,
            chain: None,
            contracts: BTreeMap::new(),
            depth: None,
            reconcile_secs: None,
            markets: ids
                .iter()
                .map(|id| MarketSpec {
                    id: market(id),
                    base: token("BTC"),
                    quote: token("USD"),
                    pool: None,
                })
                .collect(),
        }
    }

    /// A manifest listing `ids` (each on its own venue) with `fees`.
    fn manifest(ids: &[&str], fees: Vec<HandFee>) -> Arc<Manifest> {
        let mut manifest = Manifest::for_test();
        for id in ids {
            let (name, exchange) = match *id {
                KRAKEN => ("kraken", Exchange::Kraken),
                COINBASE => ("coinbase", Exchange::Coinbase),
                _ => ("orca", Exchange::Orca),
            };
            let spec = venue(name, exchange, &[id]);
            manifest.venues.insert(spec.id.clone(), spec);
        }
        manifest.fees = fees;
        Arc::new(manifest)
    }

    /// When a test's hand fee of `ppb` was set: a time of its own per fee.
    fn set_at(ppb: u32) -> UnixMicros {
        UnixMicros(u64::from(ppb).saturating_mul(1_000))
    }

    fn hand(venue_name: &str, market_id: Option<&str>, ppb: u32) -> HandFee {
        HandFee {
            venue: VenueId::parse(venue_name).unwrap(),
            market: market_id.map(market),
            taker: rate(ppb),
            created_at: set_at(ppb),
        }
    }

    fn costs(amount: u128) -> Costs {
        Costs {
            chain_fee: Some(Cost {
                asset: AssetId::parse("SOL").unwrap(),
                decimals: 9,
                amount: Amount(amount),
                source: CostSource::Chain,
                observed: UnixMicros(1),
            }),
            tip: Some(Cost {
                asset: AssetId::parse("SOL").unwrap(),
                decimals: 9,
                amount: Amount(1),
                source: CostSource::Relay,
                observed: UnixMicros(1),
            }),
        }
    }

    #[test]
    fn the_order_of_fee_sources() {
        let kraken = market(KRAKEN);
        let on_market = || hand("kraken", Some(KRAKEN), 10);
        let on_venue = || hand("kraken", None, 20);
        // A setting is observed at its row's time, never at the load.
        let setting = |ppb: u32| Some((ppb, FeeSource::Setting, set_at(ppb).0));
        // (case, hand fees, venue reading?, stored reading?, the fee
        // expected as ppb, source and observed).
        let cases = [
            (
                "setting on the market",
                vec![on_market()],
                true,
                true,
                setting(10),
            ),
            (
                "setting on the venue",
                vec![on_venue()],
                true,
                true,
                setting(20),
            ),
            (
                "both",
                vec![on_venue(), on_market()],
                true,
                true,
                setting(10),
            ),
            (
                "reading only",
                vec![],
                true,
                false,
                Some((30, FeeSource::Venue, 1)),
            ),
            (
                "reading and stored",
                vec![],
                true,
                true,
                Some((30, FeeSource::Venue, 1)),
            ),
            (
                "stored only",
                vec![],
                false,
                true,
                Some((40, FeeSource::Stored, 900)),
            ),
            ("none", vec![], false, false, None),
        ];
        for (case, fees, venue_read, stored_read, expected) in cases {
            let board = CostBoard::new();
            board.set_manifest(manifest(&[KRAKEN], fees));
            if stored_read {
                board.set_stored_fees([(kraken.clone(), reading(40, 900))]);
            }
            if venue_read {
                // Older than the stored one: a reading from this run wins
                // whatever the times.
                board.set_venue_fees([(kraken.clone(), reading(30, 1))]);
            }
            let got = board.current().venue_fee(&kraken);
            let want = expected.map(|(ppb, source, at)| VenueFee {
                rate: rate(ppb),
                paid_in: FeeToken::Input,
                rounds: FeeRounding::Up,
                source,
                observed: UnixMicros(at),
            });
            assert_eq!(got, want, "{case}");
        }
    }

    #[test]
    fn a_reading_from_this_run_beats_a_newer_stored_one() {
        let board = CostBoard::new();
        board.set_manifest(manifest(&[COINBASE], vec![]));
        let coinbase = market(COINBASE);
        board.set_venue_fees([(coinbase.clone(), reading(30, 1))]);
        board.set_stored_fees([(coinbase.clone(), reading(40, 999))]);
        let fee = board.current().venue_fee(&coinbase).unwrap();
        assert_eq!((fee.rate, fee.source), (rate(30), FeeSource::Venue));
        assert_eq!(
            (fee.paid_in, fee.rounds),
            (FeeToken::Quote, FeeRounding::Up)
        );
    }

    #[test]
    fn removing_a_setting_at_a_reload_shows_the_kept_reading() {
        let board = CostBoard::new();
        let kraken = market(KRAKEN);
        board.set_manifest(manifest(&[KRAKEN], vec![hand("kraken", None, 10)]));
        board.set_venue_fees([(kraken.clone(), reading(30, 7))]);
        let fee = board.current().venue_fee(&kraken).unwrap();
        assert_eq!(fee.source, FeeSource::Setting);
        board.set_manifest(manifest(&[KRAKEN], vec![]));
        let fee = board.current().venue_fee(&kraken).unwrap();
        assert_eq!(
            (fee.rate, fee.source, fee.observed),
            (rate(30), FeeSource::Venue, UnixMicros(7))
        );
    }

    #[test]
    fn an_on_chain_market_has_no_fee_entry() {
        let board = CostBoard::new();
        board.set_manifest(manifest(&[POOL], vec![hand("orca", None, 10)]));
        board.set_venue_fees([(market(POOL), reading(30, 1))]);
        assert_eq!(board.current().venue_fee(&market(POOL)), None);
        assert_eq!(board.dropped_writes(), 1);
    }

    #[test]
    fn a_state_taken_before_a_write_does_not_change() {
        let board = CostBoard::new();
        let (kraken, pool) = (market(KRAKEN), market(POOL));
        board.set_manifest(manifest(&[KRAKEN, POOL], vec![]));
        let before = board.current();
        board.set_venue_fees([(kraken.clone(), reading(30, 1))]);
        let after_fee = board.current();
        assert_eq!(before.venue_fee(&kraken), None);
        assert!(after_fee.venue_fee(&kraken).is_some());
        assert!(Arc::ptr_eq(before.chain(), after_fee.chain()));
        board.set_chain_costs([(pool.clone(), costs(5))]);
        let after_chain = board.current();
        assert_eq!(after_fee.chain_costs(&pool), None);
        assert_eq!(after_chain.chain_costs(&pool), Some(&costs(5)));
        assert!(Arc::ptr_eq(after_fee.fees(), after_chain.fees()));
    }

    #[test]
    fn a_write_for_an_unlisted_market_is_dropped_and_counted() {
        let board = CostBoard::new();
        board.set_manifest(manifest(&[KRAKEN], vec![]));
        board.set_venue_fees([(market(COINBASE), reading(30, 1))]);
        board.set_stored_fees([(market(COINBASE), reading(30, 1))]);
        board.set_chain_costs([(market(POOL), costs(5)), (market(KRAKEN), costs(5))]);
        let state = board.current();
        assert_eq!((state.fees().len(), state.chain().len()), (0, 0));
        assert_eq!(board.dropped_writes(), 4);
    }

    #[test]
    fn a_market_unlisted_by_a_reload_loses_its_entries() {
        let board = CostBoard::new();
        let (kraken, coinbase, pool) = (market(KRAKEN), market(COINBASE), market(POOL));
        let all = [KRAKEN, COINBASE, POOL];
        board.set_manifest(manifest(&all, vec![]));
        board.set_venue_fees([(kraken.clone(), reading(30, 1))]);
        board.set_stored_fees([(coinbase.clone(), reading(40, 1))]);
        board.set_chain_costs([(pool.clone(), costs(5))]);
        let unlisted = |board: &CostBoard| {
            let state = board.current();
            (
                state.venue_fee(&kraken),
                state.venue_fee(&coinbase),
                state.chain_costs(&pool).cloned(),
            )
        };
        board.set_manifest(manifest(&[], vec![]));
        assert_eq!(unlisted(&board), (None, None, None));
        // Listed again, the market's dropped readings do not come back.
        board.set_manifest(manifest(&all, vec![]));
        assert_eq!(unlisted(&board), (None, None, None));
    }

    #[test]
    fn a_poisoned_lock_is_recovered() {
        let board = Arc::new(CostBoard::new());
        board.set_manifest(manifest(&[KRAKEN], vec![]));
        let holder = Arc::clone(&board);
        let panicked = thread::spawn(move || {
            let _guard = holder.inner.lock();
            std::panic::resume_unwind(Box::new("a holder panics"));
        })
        .join();
        assert!(panicked.is_err() && board.inner.is_poisoned());
        board.set_venue_fees([(market(KRAKEN), reading(30, 1))]);
        assert!(board.current().venue_fee(&market(KRAKEN)).is_some());
    }

    /// A venue write for KRAKEN, then a check that the state the board now
    /// holds carries it: a stale state published by the other writer would
    /// fail the round it happens in, not only the last.
    fn kraken_round(board: &CostBoard, round: u64) {
        board.set_venue_fees([(market(KRAKEN), reading(1, round))]);
        let observed = board
            .current()
            .venue_fee(&market(KRAKEN))
            .map(|fee| fee.observed);
        assert_eq!(observed, Some(UnixMicros(round)));
    }

    /// Runs `left` and `right` on two threads for `ROUNDS` rounds each.
    fn race(board: &Arc<CostBoard>, left: fn(&CostBoard, u64), right: fn(&CostBoard, u64)) {
        const ROUNDS: u64 = 2_000;
        let spawn = |write: fn(&CostBoard, u64)| {
            let board = Arc::clone(board);
            thread::spawn(move || (1..=ROUNDS).for_each(|round| write(&board, round)))
        };
        let (a, b) = (spawn(left), spawn(right));
        a.join().unwrap();
        b.join().unwrap();
    }

    #[test]
    fn two_fee_writers_lose_no_write() {
        let board = Arc::new(CostBoard::new());
        board.set_manifest(manifest(&[KRAKEN, COINBASE], vec![]));
        race(&board, kraken_round, |board, round| {
            board.set_stored_fees([(market(COINBASE), reading(2, round))]);
            let observed = board
                .current()
                .venue_fee(&market(COINBASE))
                .map(|fee| fee.observed);
            assert_eq!(observed, Some(UnixMicros(round)));
        });
        let state = board.current();
        assert_eq!(
            state.venue_fee(&market(KRAKEN)).unwrap().observed,
            UnixMicros(2_000)
        );
        assert_eq!(
            state.venue_fee(&market(COINBASE)).unwrap().observed,
            UnixMicros(2_000)
        );
    }

    #[test]
    fn a_fee_writer_and_a_chain_writer_lose_no_write() {
        let board = Arc::new(CostBoard::new());
        board.set_manifest(manifest(&[KRAKEN, POOL], vec![]));
        race(&board, kraken_round, |board, round| {
            board.set_chain_costs([(market(POOL), costs(u128::from(round)))]);
            let held = board.current().chain_costs(&market(POOL)).cloned();
            assert_eq!(held, Some(costs(u128::from(round))));
        });
        let state = board.current();
        assert_eq!(
            state.venue_fee(&market(KRAKEN)).unwrap().observed,
            UnixMicros(2_000)
        );
        assert_eq!(state.chain_costs(&market(POOL)), Some(&costs(2_000)));
    }
}
