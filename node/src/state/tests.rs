use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use tokio::time::timeout;

use super::*;
use crate::load::venue::{venue_load, StatusCounts, VenueLoadReader};
use crate::model::{Amount, BookParts, BookSnapshot, Mark, OrderRules, Snapshot, StateVersion};
use crate::records::drops::fake::Kept;
use crate::records::{queue, QueueReceiver};

const RUN: UnixMicros = UnixMicros(1_000);
const BUILT: UnixMicros = UnixMicros(5_000_000);
const WAIT: Duration = Duration::from_secs(60);

fn eurc() -> MarketId {
    MarketId::parse("coinbase:EURC-USDC").unwrap()
}

fn usdt() -> MarketId {
    MarketId::parse("coinbase:USDT-USDC").unwrap()
}

/// A store over the two markets, on a clock the test moves.
struct Fixture {
    store: StateStore,
    records: QueueReceiver,
    lines: Kept,
    load: VenueLoadReader,
    venue: VenueLoad,
    now: Arc<AtomicU64>,
}

impl Fixture {
    fn new() -> Fixture {
        Fixture::bounded(1_000_000)
    }

    /// With the record queue bounded at `bound` bytes.
    fn bounded(bound: usize) -> Fixture {
        let (sender, records) = queue(bound, RUN, Arc::new(Kept::default()));
        let lines = Kept::default();
        let (venue, load) = venue_load();
        let now = Arc::new(AtomicU64::new(BUILT.0));
        let read = Arc::clone(&now);
        let clock: Clock = Arc::new(move || UnixMicros(read.load(Ordering::SeqCst)));
        let markets = [(eurc(), venue.clone()), (usdt(), venue.clone())];
        let store = StateStore::with_clock(markets, sender, Arc::new(lines.clone()), clock);
        Fixture {
            store,
            records,
            lines,
            load,
            venue,
            now,
        }
    }

    fn at(&self, micros: u64) {
        self.now.store(micros, Ordering::SeqCst);
    }

    fn writer(&self) -> StateWriter {
        self.store.writer(&[eurc()])
    }

    /// Every status record queued since the last call, as
    /// `(market, status, previous, at)`.
    fn statuses(&mut self) -> Vec<(MarketId, Status, Option<Status>, UnixMicros)> {
        let mut seen = vec![];
        while let Ok(queued) = self.records.try_recv() {
            if let Record::Status {
                market,
                status,
                previous,
                at,
            } = queued.stamped.record
            {
                seen.push((market, status, previous, at));
            }
        }
        seen
    }

    fn state(&self) -> MarketState {
        self.store.get(&eurc()).unwrap()
    }
}

/// A live copy of the EURC market labelled `version`, received at
/// `received`.
fn copy(version: StateVersion, received: UnixMicros) -> Publish {
    let parts = BookParts {
        market: eurc(),
        version,
        venue_time: None,
        received,
        price_decimals: 2,
        rules: OrderRules {
            size_step: Amount(1),
            min_size: Amount(0),
            min_value: None,
        },
        base_decimals: 8,
        quote_decimals: 6,
        bids: vec![],
        asks: vec![],
        depth_limit: None,
    };
    Publish::Live(Arc::new(Snapshot::Book(BookSnapshot::new(parts).unwrap())))
}

/// A new generation's first live copy, published.
fn go_live(writer: &StateWriter) -> StateVersion {
    let version = writer.new_generation(&eurc(), Mark::Sequence(1));
    writer.publish(&eurc(), copy(version, BUILT));
    version
}

fn panics(call: impl FnOnce()) -> bool {
    catch_unwind(AssertUnwindSafe(call)).is_err()
}

#[test]
fn a_first_state_is_syncing_with_one_record_and_no_line() {
    let mut fixture = Fixture::new();
    for market in [eurc(), usdt()] {
        let state = fixture.store.get(&market).unwrap();
        assert!(matches!(state, MarketState::Syncing { since: BUILT }));
    }
    assert_eq!(
        fixture.statuses(),
        [
            (eurc(), Status::Syncing, None, BUILT),
            (usdt(), Status::Syncing, None, BUILT),
        ]
    );
    assert!(fixture.lines.msgs().is_empty());
    assert_eq!(fixture.load.resyncs().get(), 0);
}

#[test]
fn each_change_sends_one_record_and_one_line() {
    let mut fixture = Fixture::new();
    fixture.statuses();
    let writer = fixture.writer();
    fixture.at(8_000_000);
    go_live(&writer);
    fixture.at(20_000_000);
    writer.publish(&eurc(), Publish::Excluded(Reason::Gap));
    fixture.at(21_500_000);
    writer.publish(&eurc(), Publish::Excluded(Reason::Crossed));
    let gap = Status::Excluded(Reason::Gap);
    let crossed = Status::Excluded(Reason::Crossed);
    assert_eq!(
        fixture.statuses(),
        [
            (
                eurc(),
                Status::Live,
                Some(Status::Syncing),
                UnixMicros(8_000_000)
            ),
            (eurc(), gap, Some(Status::Live), UnixMicros(20_000_000)),
            (eurc(), crossed, Some(gap), UnixMicros(21_500_000)),
        ]
    );
    let lasted: Vec<_> = fixture
        .lines
        .lines()
        .into_iter()
        .map(|line| match line {
            Line::MarketStatus {
                status,
                previous,
                previous_secs,
                ..
            } => (status, previous, previous_secs),
            other => panic!("{other:?}"),
        })
        .collect();
    assert_eq!(
        lasted,
        [
            (Status::Live, Status::Syncing, 3),
            (gap, Status::Live, 12),
            (crossed, gap, 1),
        ]
    );
    let state = fixture.state();
    assert_eq!(state.status(), crossed);
    assert_eq!(state.since(), UnixMicros(21_500_000));
}

#[tokio::test(start_paused = true)]
async fn the_status_a_market_already_has_is_silent() {
    let mut fixture = Fixture::new();
    fixture.statuses();
    let writer = fixture.writer();
    let mut reader = fixture.store.subscribe(&eurc()).unwrap();
    fixture.at(9_000_000);
    writer.publish(&eurc(), Publish::Syncing);
    assert!(timeout(WAIT, reader.changed()).await.is_err());
    writer.publish(&eurc(), Publish::Excluded(Reason::Silent));
    reader.latest();
    writer.publish(&eurc(), Publish::Excluded(Reason::Silent));
    assert!(timeout(WAIT, reader.changed()).await.is_err());
    assert_eq!(fixture.statuses().len(), 1, "only the change into excluded");
    assert_eq!(fixture.lines.msgs(), ["market status"]);
    assert_eq!(fixture.state().since(), UnixMicros(9_000_000));
    assert_eq!(fixture.load.resyncs().get(), 0);
}

#[tokio::test(start_paused = true)]
async fn live_on_live_keeps_since_and_wakes_the_readers() {
    let mut fixture = Fixture::new();
    let writer = fixture.writer();
    fixture.at(8_000_000);
    go_live(&writer);
    fixture.statuses();
    let mut reader = fixture.store.subscribe(&eurc()).unwrap();
    fixture.at(9_000_000);
    let next = writer.next_version(&eurc(), Mark::Sequence(2));
    writer.publish(&eurc(), copy(next, UnixMicros(8_999_000)));
    let woken = reader.changed().await.unwrap();
    assert_eq!(woken.since(), UnixMicros(8_000_000));
    assert!(fixture.statuses().is_empty());
    assert_eq!(fixture.lines.msgs(), ["market status"]);
    assert_eq!(fixture.load.updates().get(), 2);
    assert_eq!(fixture.load.take_update_lag().count(), 2);
}

#[test]
fn a_live_copy_records_its_lag_at_the_publish_clock_reading() {
    let mut fixture = Fixture::new();
    let writer = fixture.writer();
    // Received at BUILT, 5 s; published at 8 s: a lag of 3 s.
    fixture.at(8_000_000);
    go_live(&writer);
    let lag = fixture.load.take_update_lag();
    assert_eq!(lag.count(), 1);
    // The percentile is a bucket's top, at most a fifth above the value.
    let p99 = lag.p99_micros().unwrap();
    assert!((3_000_000..=3_600_000).contains(&p99), "{p99}");
}

#[test]
fn each_change_into_syncing_counts_a_resync() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    go_live(&writer);
    writer.publish(&eurc(), Publish::Syncing);
    writer.publish(&eurc(), Publish::Excluded(Reason::Gap));
    writer.publish(&eurc(), Publish::Syncing);
    assert_eq!(fixture.load.resyncs().get(), 2);
}

#[test]
fn the_status_counts_follow_each_change_of_status() {
    let fixture = Fixture::new();
    let counts = |live, syncing, excluded| StatusCounts {
        live,
        syncing,
        excluded,
    };
    // Both markets' first states.
    assert_eq!(fixture.load.statuses(), counts(0, 2, 0));
    let writer = fixture.writer();
    go_live(&writer);
    // A second live copy changes no status.
    let next = writer.next_version(&eurc(), Mark::Sequence(2));
    writer.publish(&eurc(), copy(next, BUILT));
    assert_eq!(fixture.load.statuses(), counts(1, 1, 0));
    writer.publish(&eurc(), Publish::Excluded(Reason::Gap));
    writer.publish(&eurc(), Publish::Excluded(Reason::Disconnected));
    fixture.store.task_ended(&[usdt()]);
    assert_eq!(fixture.load.statuses(), counts(0, 0, 2));
}

#[test]
fn a_reload_counts_the_markets_it_adds_and_drops_those_it_removes() {
    let fixture = Fixture::new();
    let counts = |live, syncing, excluded| StatusCounts {
        live,
        syncing,
        excluded,
    };
    let writer = fixture.writer();
    go_live(&writer);
    drop(writer);
    // EURC goes while live; BTC comes in syncing.
    fixture
        .store
        .reload([(btc(), fixture.venue.clone())], &[eurc()]);
    assert_eq!(fixture.load.statuses(), counts(0, 2, 0));
    // Added back, EURC is counted once more.
    fixture.store.reload([(eurc(), fixture.venue.clone())], &[]);
    assert_eq!(fixture.load.statuses(), counts(0, 3, 0));
}

#[test]
fn a_writer_outliving_its_markets_removal_moves_no_count() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    fixture.store.reload([], &[eurc()]);
    let after_removal = fixture.load.statuses();
    assert_eq!(after_removal.syncing, 1);
    // The old handle still publishes into its removed entry.
    writer.publish(&eurc(), Publish::Syncing);
    assert_eq!(fixture.load.statuses(), after_removal);
    assert_eq!(fixture.load.resyncs().get(), 0);
    writer.publish(&eurc(), Publish::Excluded(Reason::Gap));
    assert_eq!(fixture.load.statuses(), after_removal);
}

/// A manifest of `venues`, each an exchange with its markets.
fn manifest_of(venues: &[(&str, &[MarketId])]) -> Manifest {
    use crate::manifest::{MarketSpec, VenueSpec};
    use crate::model::{AssetId, Exchange, Token};
    let token = |asset: &str| Token {
        asset: AssetId::parse(asset).unwrap(),
        decimals: 6,
    };
    let mut manifest = Manifest::for_test();
    for &(id, markets) in venues {
        let spec = VenueSpec {
            id: VenueId::parse(id).unwrap(),
            exchange: Exchange::Coinbase,
            chain: None,
            contracts: BTreeMap::new(),
            depth: None,
            reconcile_secs: None,
            markets: markets
                .iter()
                .map(|market| MarketSpec {
                    id: market.clone(),
                    base: token("EURC"),
                    quote: token("USDC"),
                    pool: None,
                })
                .collect(),
        };
        manifest.venues.insert(spec.id.clone(), spec);
    }
    manifest
}

#[test]
fn the_manifest_setter_moves_the_markets_and_hands_out_only_new_venues() {
    let mut fixture = Fixture::new();
    fixture.statuses();
    let kraken = MarketId::parse("kraken:BTC-USD").unwrap();
    let manifest = manifest_of(&[
        ("coinbase", &[eurc(), btc()]),
        ("kraken", std::slice::from_ref(&kraken)),
    ]);
    let readers = fixture.store.set_manifest(&manifest);

    assert_eq!(fixture.store.markets(), [btc(), eurc(), kraken.clone()]);
    let removed = (usdt(), Status::Excluded(Reason::Removed));
    let statuses: Vec<_> = fixture
        .statuses()
        .into_iter()
        .map(|(market, status, ..)| (market, status))
        .collect();
    assert_eq!(
        statuses,
        [
            removed,
            (btc(), Status::Syncing),
            (kraken.clone(), Status::Syncing)
        ]
    );
    // Coinbase's markets count on the set the store already had.
    assert_eq!(fixture.load.statuses().syncing, 2);
    let [(venue, reader)] = readers.as_slice() else {
        panic!("one new venue: {readers:?}");
    };
    assert_eq!(venue.as_str(), "kraken");
    assert_eq!(reader.statuses().syncing, 1);

    // The same manifest again changes nothing and hands out nothing.
    assert!(fixture.store.set_manifest(&manifest).is_empty());
    assert!(fixture.statuses().is_empty());
    // Kraken removed, then added back, counts on its first set.
    fixture
        .store
        .set_manifest(&manifest_of(&[("coinbase", &[eurc()])]));
    assert_eq!(reader.statuses().syncing, 0);
    assert!(fixture.store.set_manifest(&manifest).is_empty());
    assert_eq!(reader.statuses().syncing, 1);
}

#[test]
fn labels_run_through_generations() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    let label = |version: StateVersion| (version.generation, version.count);
    let mark = Mark::Slot(1);
    assert_eq!(label(writer.new_generation(&eurc(), mark)), (0, 0));
    assert_eq!(label(writer.next_version(&eurc(), mark)), (0, 1));
    assert_eq!(label(writer.next_version(&eurc(), mark)), (0, 2));
    assert_eq!(label(writer.new_generation(&eurc(), mark)), (1, 0));
    assert_eq!(label(writer.next_version(&eurc(), mark)), (1, 1));
    assert_eq!(writer.next_version(&eurc(), mark).mark, mark);
}

#[test]
fn a_market_the_handle_does_not_own_panics() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    assert!(panics(|| writer.publish(&usdt(), Publish::Syncing)));
    assert!(panics(|| {
        writer.new_generation(&usdt(), Mark::Slot(1));
    }));
    assert!(panics(|| {
        writer.next_version(&usdt(), Mark::Slot(1));
    }));
    assert!(fixture.lines.msgs().is_empty());
}

#[test]
fn a_label_before_the_first_generation_panics() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    assert!(panics(|| {
        writer.next_version(&eurc(), Mark::Slot(1));
    }));
    // The lock the panic poisoned still serves.
    assert_eq!(writer.new_generation(&eurc(), Mark::Slot(1)).generation, 0);
}

#[test]
fn a_label_that_would_run_out_panics() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    writer.new_generation(&eurc(), Mark::Slot(1));
    let entry = Arc::clone(&fixture.store.read().current[&eurc()]);
    entry.lock().next_count = u64::MAX;
    assert!(panics(|| {
        writer.next_version(&eurc(), Mark::Slot(1));
    }));
    entry.lock().generation = Some(u32::MAX);
    assert!(panics(|| {
        writer.new_generation(&eurc(), Mark::Slot(1));
    }));
}

#[test]
fn a_copy_failing_the_rebuild_check_is_not_published() {
    let mut fixture = Fixture::new();
    let writer = fixture.writer();
    let first = go_live(&writer);
    writer.publish(&eurc(), Publish::Syncing);
    fixture.statuses();
    // The same generation after leaving live for syncing.
    let stale = writer.next_version(&eurc(), Mark::Sequence(9));
    assert!(panics(|| writer.publish(&eurc(), copy(stale, BUILT))));
    assert_eq!(fixture.state().status(), Status::Syncing);
    assert!(fixture.statuses().is_empty());
    // A copy of a generation other than the current one.
    writer.new_generation(&eurc(), Mark::Sequence(10));
    assert!(panics(|| writer.publish(&eurc(), copy(first, BUILT))));
    // The rebuilt generation passes.
    let rebuilt = writer.next_version(&eurc(), Mark::Sequence(11));
    writer.publish(&eurc(), copy(rebuilt, BUILT));
    assert_eq!(fixture.state().status(), Status::Live);
}

#[test]
fn a_halted_market_goes_live_again_in_the_same_generation() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    go_live(&writer);
    writer.publish(&eurc(), Publish::Excluded(Reason::Halted));
    let next = writer.next_version(&eurc(), Mark::Sequence(2));
    writer.publish(&eurc(), copy(next, BUILT));
    assert_eq!(fixture.state().status(), Status::Live);
}

#[test]
fn a_task_ended_excludes_and_keeps_an_exclusion() {
    let mut fixture = Fixture::new();
    let writer = fixture.writer();
    go_live(&writer);
    fixture.at(7_000_000);
    fixture
        .store
        .writer(&[usdt()])
        .publish(&usdt(), Publish::Excluded(Reason::Gap));
    fixture.statuses();
    fixture.at(9_000_000);
    let before = fixture.lines.lines().len();
    fixture.store.task_ended(&[eurc(), usdt()]);
    let disconnected = Status::Excluded(Reason::Disconnected);
    // One line, for the market it excluded, none for the one it kept.
    let lines = fixture.lines.lines();
    match &lines[before..] {
        [Line::MarketStatus { market, status, .. }] => {
            assert_eq!(market.as_str(), eurc().as_str());
            assert_eq!(*status, disconnected);
        }
        other => panic!("{other:?}"),
    }
    assert_eq!(
        fixture.statuses(),
        [(
            eurc(),
            disconnected,
            Some(Status::Live),
            UnixMicros(9_000_000)
        )]
    );
    let kept = fixture.store.get(&usdt()).unwrap();
    assert_eq!(kept.status(), Status::Excluded(Reason::Gap));
    assert_eq!(kept.since(), UnixMicros(7_000_000));
    // The next live copy must be rebuilt.
    let same = writer.next_version(&eurc(), Mark::Sequence(2));
    assert!(panics(|| writer.publish(&eurc(), copy(same, BUILT))));
    go_live(&writer);
    assert_eq!(fixture.state().status(), Status::Live);
}

#[tokio::test(start_paused = true)]
async fn a_reader_skips_to_the_latest_and_sees_the_market_gone() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    let mut reader = fixture.store.subscribe(&eurc()).unwrap();
    assert!(fixture
        .store
        .subscribe(&MarketId::parse("coinbase:BTC-USD").unwrap())
        .is_none());
    assert_eq!(reader.latest().status(), Status::Syncing);
    let reasons = [
        Reason::Gap,
        Reason::Silent,
        Reason::Crossed,
        Reason::Reorg,
        Reason::Unsupported,
    ];
    for reason in reasons {
        writer.publish(&eurc(), Publish::Excluded(reason));
    }
    let woken = reader.changed().await.unwrap();
    assert_eq!(woken.status(), Status::Excluded(Reason::Unsupported));
    assert!(timeout(WAIT, reader.changed()).await.is_err());
    drop(writer);
    drop(fixture);
    assert_eq!(reader.changed().await.unwrap_err(), MarketGone);
}

#[test]
fn two_cloned_handles_keep_the_record_order() {
    let mut fixture = Fixture::new();
    fixture.statuses();
    let writer = fixture.writer();
    let threads: Vec<_> = [Reason::Gap, Reason::Silent]
        .into_iter()
        .map(|reason| {
            let writer = writer.clone();
            thread::spawn(move || {
                for _ in 0..500 {
                    writer.publish(&eurc(), Publish::Excluded(reason));
                    writer.publish(&eurc(), Publish::Syncing);
                }
            })
        })
        .collect();
    for thread in threads {
        thread.join().unwrap();
    }
    let statuses = fixture.statuses();
    assert!(statuses.len() >= 1_000);
    let mut before = Status::Syncing;
    for (_, status, previous, _) in statuses {
        assert_eq!(previous, Some(before));
        before = status;
    }
    assert_eq!(before, fixture.state().status());
}

#[test]
fn a_refused_record_still_changes_the_state_and_writes_the_line() {
    let mut fixture = Fixture::bounded(0);
    let writer = fixture.writer();
    writer.publish(&eurc(), Publish::Excluded(Reason::Gap));
    assert!(fixture.statuses().is_empty());
    assert_eq!(fixture.state().status(), Status::Excluded(Reason::Gap));
    assert_eq!(fixture.lines.msgs(), ["market status"]);
}

fn btc() -> MarketId {
    MarketId::parse("coinbase:BTC-USDC").unwrap()
}

#[tokio::test(start_paused = true)]
async fn a_removal_records_removed_and_then_the_market_is_gone() {
    let mut fixture = Fixture::new();
    fixture.statuses();
    let mut reader = fixture.store.subscribe(&eurc()).unwrap();
    let waiting = tokio::spawn(async move {
        let last = reader.changed().await;
        let gone = reader.changed().await;
        (last, gone, reader.latest())
    });
    tokio::task::yield_now().await;
    fixture.at(6_000_000);
    fixture.store.reload([], &[eurc()]);
    let removed = Status::Excluded(Reason::Removed);
    assert_eq!(
        fixture.statuses(),
        [(
            eurc(),
            removed,
            Some(Status::Syncing),
            UnixMicros(6_000_000)
        )]
    );
    assert_eq!(fixture.lines.msgs(), ["market status"]);
    let (last, gone, latest) = waiting.await.unwrap();
    assert_eq!(last.unwrap().status(), removed);
    assert_eq!(gone.unwrap_err(), MarketGone);
    assert_eq!(latest.status(), removed);
    assert!(fixture.store.subscribe(&eurc()).is_none());
    assert!(fixture.store.get(&eurc()).is_none());
    assert_eq!(fixture.store.markets(), [usdt()]);
}

#[test]
fn an_added_market_starts_syncing_with_one_record_and_no_line() {
    let mut fixture = Fixture::new();
    fixture.statuses();
    fixture.at(7_000_000);
    fixture.store.reload([(btc(), fixture.venue.clone())], &[]);
    let since = UnixMicros(7_000_000);
    assert!(matches!(
        fixture.store.get(&btc()),
        Some(MarketState::Syncing { since: at }) if at == since
    ));
    assert_eq!(fixture.statuses(), [(btc(), Status::Syncing, None, since)]);
    assert!(fixture.lines.msgs().is_empty());
    assert_eq!(fixture.store.markets(), [btc(), eurc(), usdt()]);
}

#[test]
fn a_market_added_back_continues_its_generation() {
    let mut fixture = Fixture::new();
    let writer = fixture.writer();
    let first = go_live(&writer);
    drop(writer);
    fixture.store.task_ended(&[eurc()]);
    fixture.store.reload([], &[eurc()]);
    fixture.statuses();
    fixture.store.reload([(eurc(), fixture.venue.clone())], &[]);
    assert_eq!(
        fixture.statuses(),
        [(
            eurc(),
            Status::Syncing,
            Some(Status::Excluded(Reason::Removed)),
            BUILT
        )]
    );
    let writer = fixture.writer();
    let next = go_live(&writer);
    assert_eq!(next.generation, first.generation + 1);
    assert_eq!(fixture.state().status(), Status::Live);
}

#[tokio::test(start_paused = true)]
async fn a_reload_leaves_an_untouched_market_alone() {
    let mut fixture = Fixture::new();
    fixture.statuses();
    let mut reader = fixture.store.subscribe(&usdt()).unwrap();
    fixture
        .store
        .reload([(btc(), fixture.venue.clone())], &[eurc()]);
    assert!(fixture
        .statuses()
        .iter()
        .all(|(market, ..)| *market != usdt()));
    assert!(timeout(WAIT, reader.changed()).await.is_err());
}

#[tokio::test(start_paused = true)]
async fn watch_markets_wakes_once_per_reload_that_changes_the_set() {
    let fixture = Fixture::new();
    let mut set = fixture.store.watch_markets();
    fixture
        .store
        .reload([(btc(), fixture.venue.clone())], &[eurc()]);
    assert_eq!(set.changed().await, [btc(), usdt()]);
    // Adding a market it has and removing one it lacks changes nothing.
    fixture
        .store
        .reload([(usdt(), fixture.venue.clone())], &[eurc()]);
    assert!(timeout(WAIT, set.changed()).await.is_err());
}

#[test]
fn the_removed_reason_is_spelled_removed() {
    assert_eq!(Reason::Removed.as_str(), "removed");
}

/// One status after another, each a change, `count` times over.
fn changes(count: usize) -> impl Iterator<Item = Publish> {
    [Reason::Gap, Reason::Silent]
        .into_iter()
        .cycle()
        .take(count)
        .map(Publish::Excluded)
}

#[tokio::test(start_paused = true)]
async fn a_set_reader_leaves_out_markets_the_store_does_not_have() {
    let fixture = Fixture::new();
    let unknown = MarketId::parse("coinbase:BTC-USD").unwrap();
    let mut set = fixture.store.market_set(&[unknown.clone(), eurc(), eurc()]);
    assert!(set.latest(&unknown).is_none());
    assert!(set.latest(&usdt()).is_none());
    assert_eq!(
        set.latest(&eurc()).map(|s| s.status()),
        Some(Status::Syncing)
    );
    assert!(timeout(WAIT, set.changed()).await.is_err());
    // Named twice, it is watched once and listed once.
    assert_eq!(watchers(&fixture, &eurc()), 1);
    fixture
        .writer()
        .publish(&eurc(), Publish::Excluded(Reason::Gap));
    assert_eq!(set.changed().await, [eurc()]);
}

#[tokio::test(start_paused = true)]
async fn many_publishes_of_one_market_list_it_once() {
    let fixture = Fixture::new();
    let writer = fixture.store.writer(&[eurc(), usdt()]);
    let mut set = fixture.store.market_set(&[usdt(), eurc()]);
    for update in changes(5) {
        writer.publish(&eurc(), update);
    }
    writer.publish(&usdt(), Publish::Excluded(Reason::Gap));
    assert_eq!(set.changed().await, [eurc(), usdt()]);
    assert!(timeout(WAIT, set.changed()).await.is_err());
    let state = set.latest(&eurc()).unwrap();
    assert_eq!(state.status(), Status::Excluded(Reason::Gap));
}

#[tokio::test(start_paused = true)]
async fn a_waiting_set_reader_is_woken_by_a_publish() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    let mut set = fixture.store.market_set(&[eurc(), usdt()]);
    let waiting = tokio::spawn(async move { set.changed().await });
    tokio::task::yield_now().await;
    assert!(!waiting.is_finished());
    writer.publish(&eurc(), Publish::Excluded(Reason::Gap));
    assert_eq!(waiting.await.unwrap(), [eurc()]);
}

#[tokio::test(start_paused = true)]
async fn the_status_a_market_already_has_flags_no_set_reader() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    let mut set = fixture.store.market_set(&[eurc()]);
    writer.publish(&eurc(), Publish::Syncing);
    assert!(timeout(WAIT, set.changed()).await.is_err());
}

#[tokio::test(start_paused = true)]
async fn a_dropped_set_reader_is_no_longer_flagged() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    let kept = fixture.store.market_set(&[eurc()]);
    drop(fixture.store.market_set(&[eurc()]));
    assert_eq!(watchers(&fixture, &eurc()), 2);
    writer.publish(&eurc(), Publish::Excluded(Reason::Gap));
    assert_eq!(watchers(&fixture, &eurc()), 1);
    drop(kept);
}

/// How many set readers one market's side keeps.
fn watchers(fixture: &Fixture, market: &MarketId) -> usize {
    let entry = Arc::clone(&fixture.store.read().current[market]);
    let count = entry.lock().watchers.len();
    count
}

#[tokio::test(start_paused = true)]
async fn publish_does_not_wait_on_a_set_reader_never_polled() {
    let fixture = Fixture::new();
    let writer = fixture.writer();
    let mut idle = fixture.store.market_set(&[eurc(), usdt()]);
    // On this one thread, a publish that waited for the reader would
    // never return.
    for update in changes(10_000) {
        writer.publish(&eurc(), update);
    }
    // What the reader owes is one flag, not ten thousand.
    assert_eq!(idle.changed().await, [eurc()]);
    assert!(timeout(WAIT, idle.changed()).await.is_err());
}

#[tokio::test(start_paused = true)]
async fn a_removed_market_is_listed_once_then_has_no_state() {
    let fixture = Fixture::new();
    let mut set = fixture.store.market_set(&[eurc(), usdt()]);
    // A writer outliving its task keeps the entry, and its topic, alive.
    let writer = fixture.writer();
    fixture.store.reload([], &[eurc()]);
    assert_eq!(set.changed().await, [eurc()]);
    assert!(set.latest(&eurc()).is_none());
    assert!(set.latest(&usdt()).is_some());
    drop(writer);
    assert!(set.latest(&eurc()).is_none());
    assert!(timeout(WAIT, set.changed()).await.is_err());
}

#[tokio::test(start_paused = true)]
async fn a_writer_outliving_a_removal_does_not_bring_the_market_back() {
    let fixture = Fixture::new();
    let mut set = fixture.store.market_set(&[eurc()]);
    let writer = fixture.writer();
    fixture.store.reload([], &[eurc()]);
    assert_eq!(set.changed().await, [eurc()]);
    // A publish through the old entry, after the removal.
    writer.publish(&eurc(), Publish::Syncing);
    assert!(set.latest(&eurc()).is_none());
    assert!(timeout(WAIT, set.changed()).await.is_err());
}

#[tokio::test(start_paused = true)]
async fn a_market_added_back_is_in_no_earlier_set() {
    let fixture = Fixture::new();
    let mut set = fixture.store.market_set(&[eurc()]);
    fixture.store.reload([], &[eurc()]);
    assert_eq!(set.changed().await, [eurc()]);
    fixture.store.reload([(eurc(), fixture.venue.clone())], &[]);
    let writer = fixture.writer();
    writer.publish(&eurc(), Publish::Excluded(Reason::Gap));
    assert!(timeout(WAIT, set.changed()).await.is_err());
    assert!(set.latest(&eurc()).is_none());
    assert_eq!(watchers(&fixture, &eurc()), 0);
}
