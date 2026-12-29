use std::sync::atomic::{AtomicU64, Ordering};

use tokio::task::{yield_now, JoinHandle};
use tokio::time::advance;

use super::*;
use crate::load::venue::{venue_load, VenueLoad};
use crate::model::{
    Amount, BookParts, BookSnapshot, Level, Mark, MarketId, OrderRules, Publish, Reason,
    StateVersion, UnixMicros,
};
use crate::records::drops::fake::Kept;
use crate::records::{fixtures, queue, QueueReceiver};
use crate::supervisor::effects::fake::Journal;
use crate::supervisor::task::fake;

const RUN: UnixMicros = UnixMicros(1_000);
const EVERY: Duration = Duration::from_secs(10);

fn eurc() -> MarketId {
    MarketId::parse("coinbase:EURC-USDC").unwrap()
}

fn usdt() -> MarketId {
    MarketId::parse("coinbase:USDT-USDC").unwrap()
}

fn kraken() -> MarketId {
    MarketId::parse("kraken:EURC-USDC").unwrap()
}

/// A store over three markets on two venues, a sampler over them, and a
/// clock that reads one higher on each call.
struct Fixture {
    store: Arc<StateStore>,
    records: QueueReceiver,
    parts: SamplerParts,
    /// The load counters a reload's added market is given.
    venue: VenueLoad,
}

impl Fixture {
    fn new() -> Fixture {
        let (sender, records) = queue(usize::MAX, RUN, Arc::new(Kept::default()));
        let (venue, _load) = venue_load();
        let ticks = Arc::new(AtomicU64::new(0));
        let clock: Clock = Arc::new(move || UnixMicros(ticks.fetch_add(1, Ordering::SeqCst)));
        let store = Arc::new(StateStore::with_clock(
            [eurc(), usdt(), kraken()].map(|market| (market, venue.clone())),
            sender.clone(),
            Arc::new(Kept::default()),
            Arc::clone(&clock),
        ));
        let parts = SamplerParts {
            store: Arc::clone(&store),
            records: sender,
            every: EVERY,
            clock,
        };
        let mut fixture = Fixture {
            store,
            records,
            parts,
            venue,
        };
        // The first states' records.
        fixture.samples();
        fixture
    }

    /// Publishes a new generation's first live copy of `market`.
    fn go_live(&self, market: &MarketId) -> Arc<Snapshot> {
        let writer = self.store.writer(std::slice::from_ref(market));
        let version = writer.new_generation(market, Mark::Sequence(1));
        let snapshot = Arc::new(Snapshot::Book(book(market, version)));
        writer.publish(market, Publish::Live(Arc::clone(&snapshot)));
        snapshot
    }

    fn exclude(&self, market: &MarketId) {
        let writer = self.store.writer(std::slice::from_ref(market));
        writer.publish(market, Publish::Excluded(Reason::Halted));
    }

    /// The sampler running on its own stop, started now.
    async fn start(&self) -> (Stop, JoinHandle<()>) {
        let stop = fake::context().stop;
        let parts = self.parts.clone();
        let running = stop.clone();
        let task = tokio::spawn(async move { parts.run(&running).await });
        settle().await;
        (stop, task)
    }

    /// Every book sample queued since the last call, as `(market, version,
    /// at, bids, asks)`; every other record is dropped.
    #[expect(clippy::type_complexity, reason = "a test's tuple")]
    fn samples(
        &mut self,
    ) -> Vec<(
        MarketId,
        StateVersion,
        UnixMicros,
        Arc<[Level]>,
        Arc<[Level]>,
    )> {
        let mut seen = vec![];
        while let Ok(queued) = self.records.try_recv() {
            if let Record::Sample {
                market,
                version,
                at,
                body: SampleBody::Book { bids, asks, .. },
                ..
            } = queued.stamped.record
            {
                seen.push((market, version, at, bids, asks));
            }
        }
        seen
    }
}

/// A one-level book of `market` labelled `version`.
fn book(market: &MarketId, version: StateVersion) -> BookSnapshot {
    let level = |price| Level {
        price,
        size: Amount(5),
    };
    let parts = BookParts {
        market: market.clone(),
        version,
        venue_time: Some(UnixMicros(7)),
        received: UnixMicros(9),
        price_decimals: 4,
        rules: OrderRules {
            size_step: Amount(1),
            min_size: Amount(0),
            min_value: None,
        },
        base_decimals: 6,
        quote_decimals: 6,
        bids: vec![level(99)],
        asks: vec![level(101)],
        depth_limit: None,
    };
    BookSnapshot::new(parts).unwrap()
}

/// Lets the sampler, on this one-thread runtime, run what is due now.
async fn settle() {
    for _ in 0..4 {
        yield_now().await;
    }
}

#[tokio::test(start_paused = true)]
async fn no_sample_comes_before_the_first_interval() {
    let mut fixture = Fixture::new();
    fixture.go_live(&eurc());
    let (_stop, _task) = fixture.start().await;
    advance(EVERY - Duration::from_millis(1)).await;
    settle().await;
    assert!(fixture.samples().is_empty());
    advance(Duration::from_millis(1)).await;
    settle().await;
    assert_eq!(fixture.samples().len(), 1);
}

#[tokio::test(start_paused = true)]
async fn each_tick_samples_every_live_book_at_one_reading() {
    let mut fixture = Fixture::new();
    fixture.go_live(&eurc());
    fixture.go_live(&kraken());
    let (_stop, _task) = fixture.start().await;
    advance(EVERY).await;
    settle().await;
    let samples = fixture.samples();
    let markets: Vec<_> = samples.iter().map(|sample| sample.0.clone()).collect();
    assert_eq!(markets, [eurc(), kraken()]);
    assert_eq!(samples[0].2, samples[1].2);
}

#[tokio::test(start_paused = true)]
async fn a_sample_carries_the_fields_of_its_copy() {
    let (sender, mut records) = queue(usize::MAX, RUN, Arc::new(Kept::default()));
    let mut fixture = Fixture::new();
    fixture.parts.records = sender;
    fixture.go_live(&eurc());
    fixture.parts.tick();
    let Record::Sample {
        market,
        version,
        at: _,
        venue_time,
        received,
        base_decimals,
        quote_decimals,
        body: SampleBody::Book { price_decimals, .. },
    } = records.try_recv().unwrap().stamped.record
    else {
        panic!("not a sample");
    };
    assert_eq!(market, eurc());
    assert_eq!(version.mark, Mark::Sequence(1));
    assert_eq!(venue_time, Some(UnixMicros(7)));
    assert_eq!(received, UnixMicros(9));
    assert_eq!((price_decimals, base_decimals, quote_decimals), (4, 6, 6));
    assert!(fixture.samples().is_empty());
}

#[tokio::test(start_paused = true)]
async fn an_unmoved_book_is_sampled_again_with_its_label_and_a_later_at() {
    let mut fixture = Fixture::new();
    fixture.go_live(&eurc());
    let (_stop, _task) = fixture.start().await;
    advance(EVERY).await;
    settle().await;
    advance(EVERY).await;
    settle().await;
    let samples = fixture.samples();
    assert_eq!(samples.len(), 2);
    assert_eq!(samples[0].1, samples[1].1);
    assert!(samples[1].2 > samples[0].2);
}

#[tokio::test(start_paused = true)]
async fn syncing_and_excluded_markets_send_nothing() {
    let mut fixture = Fixture::new();
    fixture.go_live(&kraken());
    fixture.exclude(&kraken());
    // `eurc` and `usdt` are still syncing.
    fixture.parts.tick();
    assert!(fixture.samples().is_empty());
}

#[tokio::test(start_paused = true)]
async fn a_reload_is_followed_at_the_next_tick() {
    let mut fixture = Fixture::new();
    fixture.go_live(&eurc());
    let added = MarketId::parse("coinbase:PYUSD-USDC").unwrap();
    let removed = [eurc()];
    fixture
        .store
        .reload([(added.clone(), fixture.venue.clone())], &removed);
    fixture.go_live(&added);
    fixture.parts.tick();
    let markets: Vec<_> = fixture
        .samples()
        .into_iter()
        .map(|sample| sample.0)
        .collect();
    assert_eq!(markets, [added]);
}

#[tokio::test(start_paused = true)]
async fn the_level_lists_are_shared_not_copied() {
    let mut fixture = Fixture::new();
    let snapshot = fixture.go_live(&eurc());
    let Snapshot::Book(book) = snapshot.as_ref() else {
        unreachable!("the fixture goes live with a book");
    };
    let (bids, asks) = book.levels();
    fixture.parts.tick();
    let sample = fixture.samples().pop().unwrap();
    assert!(Arc::ptr_eq(&sample.3, &bids));
    assert!(Arc::ptr_eq(&sample.4, &asks));
}

#[tokio::test(start_paused = true)]
async fn a_live_pool_is_sent_beside_the_books() {
    let (sender, mut records) = queue(usize::MAX, RUN, Arc::new(Kept::default()));
    let mut fixture = Fixture::new();
    fixture.parts.records = sender;
    fixture.go_live(&eurc());
    let writer = fixture.store.writer(&[kraken()]);
    writer.new_generation(&kraken(), Mark::Sequence(1));
    let pool = fixtures::pool();
    let live = Arc::new(Snapshot::Pool(Arc::clone(&pool)));
    writer.publish(&kraken(), Publish::Live(live));
    fixture.parts.tick();
    let Record::Sample { market, .. } = records.try_recv().unwrap().stamped.record else {
        panic!("not a sample");
    };
    assert_eq!(market, eurc());
    let Record::Sample {
        market,
        body: SampleBody::Pool(held),
        ..
    } = records.try_recv().unwrap().stamped.record
    else {
        panic!("not a pool sample");
    };
    assert_eq!(market, kraken());
    assert!(Arc::ptr_eq(&held, &pool));
    assert!(records.try_recv().is_err());
}

#[test]
fn a_pool_sample_shares_the_live_copy_and_carries_its_fields() {
    let pool = fixtures::pool();
    let live = Snapshot::Pool(Arc::clone(&pool));
    let Record::Sample {
        market,
        version,
        at,
        venue_time,
        received,
        base_decimals,
        quote_decimals,
        body: SampleBody::Pool(held),
    } = sample(kraken(), &live, UnixMicros(42))
    else {
        panic!("not a pool sample");
    };
    assert!(Arc::ptr_eq(&held, &pool));
    assert_eq!(market, kraken());
    assert_eq!(at, UnixMicros(42));
    assert_eq!(version, *Quote::version(pool.as_ref()));
    assert_eq!(venue_time, Quote::venue_time(pool.as_ref()));
    assert_eq!(received, Quote::received(pool.as_ref()));
    assert_eq!(
        (base_decimals, quote_decimals),
        (pool.base_decimals(), pool.quote_decimals())
    );
}

#[tokio::test(start_paused = true)]
async fn a_late_tick_is_followed_by_a_full_interval() {
    let mut fixture = Fixture::new();
    fixture.go_live(&eurc());
    let (_stop, _task) = fixture.start().await;
    // The first tick is due at 10 s and comes at 25 s; no catch-up tick.
    advance(EVERY + EVERY + EVERY / 2).await;
    settle().await;
    assert_eq!(fixture.samples().len(), 1);
    advance(EVERY - Duration::from_millis(1)).await;
    settle().await;
    assert!(fixture.samples().is_empty());
    advance(Duration::from_millis(1)).await;
    settle().await;
    assert_eq!(fixture.samples().len(), 1);
}

#[tokio::test(start_paused = true)]
async fn the_task_ends_on_the_stop_with_no_last_sample() {
    let mut fixture = Fixture::new();
    fixture.go_live(&eurc());
    let (stop, task) = fixture.start().await;
    advance(EVERY / 2).await;
    fake::set(&stop);
    task.await.unwrap();
    assert!(fixture.samples().is_empty());
}

#[tokio::test(start_paused = true)]
async fn its_run_returns_ok_on_the_stop() {
    let fixture = Fixture::new();
    let spec = spec(fixture.parts.clone());
    assert_eq!(spec.kind, TaskKind::Sampler);
    assert!(spec.markets.is_empty());
    let context = fake::context();
    let stop = context.stop.clone();
    let run = tokio::spawn((spec.run)(context));
    fake::set(&stop);
    assert!(run.await.unwrap().is_ok());
}

#[tokio::test(start_paused = true)]
async fn it_registers_only_with_both_modules_on() {
    let fixture = Fixture::new();
    for (modules, wanted) in [
        (vec![Module::Ingest], false),
        (vec![Module::Record], false),
        (vec![Module::Ingest, Module::Record], true),
    ] {
        let (mut supervisor, _handle) = Supervisor::with_random(Journal::new().effects(), || 0);
        let registered = register(
            &mut supervisor,
            &Modules::of(&modules),
            fixture.parts.clone(),
        )
        .unwrap();
        assert_eq!(registered, wanted);
    }
}
