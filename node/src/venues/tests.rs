//! A scripted adapter, not a venue, started from a manifest row through
//! the start's own path of building its ingest tasks.

use std::collections::BTreeMap;
use std::io;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, SystemTime};

use bytes::Bytes;
use tokio::sync::Notify;
use tokio::time::timeout;

use super::*;
use crate::logger::Logger;
use crate::manifest::{ChainSpec, DataFee, Manifest, MarketSpec};
use crate::model::{
    AdapterError, Amount, AssetId, BookParts, BookSnapshot, ChainName, Mark, OrderRules, Publish,
    Reason, Snapshot, StateVersion, Status, Token, UnixMicros, VenueId,
};
use crate::node_log;
use crate::records::{QueueReceiver, Record};
use crate::runtime::reload::{build_tasks, BuildFn};
use crate::settings::{Module, Modules};
use crate::state::StateStore;
use crate::supervisor::run_loop::Supervisor;

fn btc() -> MarketId {
    MarketId::parse("kraken:BTC-USD").unwrap()
}

/// A venue of `exchange` turning on `market`, on no chain.
fn venue(exchange: Exchange, market: &MarketId) -> VenueSpec {
    let token = |asset: &str| Token {
        asset: AssetId::parse(asset).unwrap(),
        decimals: 6,
    };
    VenueSpec {
        id: VenueId::parse(exchange.as_str()).unwrap(),
        exchange,
        chain: None,
        contracts: BTreeMap::new(),
        depth: None,
        reconcile_secs: None,
        markets: vec![MarketSpec {
            id: market.clone(),
            base: token("BTC"),
            quote: token("USD"),
            pool: None,
        }],
    }
}

/// A live copy of `market`, empty, at `version`.
fn copy(market: &MarketId, version: StateVersion) -> Publish {
    let parts = BookParts {
        market: market.clone(),
        version,
        venue_time: None,
        received: UnixMicros(1),
        price_decimals: 1,
        rules: OrderRules {
            size_step: Amount(1),
            min_size: Amount(0),
            min_value: None,
        },
        base_decimals: 6,
        quote_decimals: 6,
        bids: vec![],
        asks: vec![],
        depth_limit: None,
    };
    Publish::Live(Arc::new(Snapshot::Book(BookSnapshot::new(parts).unwrap())))
}

/// How many times the scripted adapter has been built.
static BUILT: AtomicUsize = AtomicUsize::new(0);
/// Lets the scripted adapter's current run end.
static END: Notify = Notify::const_new();

/// The scripted adapter: every run publishes a live copy of its one market
/// and sends one raw record; the first then ends in an error once told to
/// end, the second in a panic, and every later one waits for its stop.
fn scripted(parts: AdapterParts, context: TaskContext) -> TaskFuture {
    let run = BUILT.fetch_add(1, Ordering::SeqCst);
    Box::pin(async move {
        let market = parts.venue.markets[0].id.clone();
        let version = parts.state.new_generation(&market, Mark::Sequence(1));
        parts.state.publish(&market, copy(&market, version));
        // The manifest has no retention rule, so its raw messages are kept.
        if parts.raw {
            parts.records.send(Record::Raw {
                venue: parts.venue.id.clone(),
                market: Some(market),
                received: parts.records.now(),
                bytes: Bytes::from_static(b"{}"),
            });
        }
        match run {
            0 => {
                END.notified().await;
                Err(AdapterError::Failed("scripted".into()))
            }
            1 => {
                END.notified().await;
                panic!("scripted");
            }
            _ => {
                context.stop.wait().await;
                Ok(())
            }
        }
    })
}

/// What the queue carried for the market, in order.
#[derive(Debug, PartialEq, Eq)]
enum Queued {
    Status(Status),
    Raw,
}

/// Far past the longest restart wait (60 seconds plus a quarter), so a run
/// that never comes fails the test instead of hanging it.
const WAIT: Duration = Duration::from_secs(600);

/// The next `n` of the market's status and raw records.
async fn next(queue: &mut QueueReceiver, n: usize) -> Vec<Queued> {
    let mut seen = vec![];
    while seen.len() < n {
        let queued = timeout(WAIT, queue.recv()).await.expect("a record in time");
        match queued.unwrap().stamped.record {
            Record::Status { market, status, .. } if market == btc() => {
                seen.push(Queued::Status(status));
            }
            Record::Raw { .. } => seen.push(Queued::Raw),
            _ => {}
        }
    }
    seen
}

#[tokio::test(start_paused = true)]
async fn a_scripted_adapter_publishes_records_and_is_set_aside_when_it_ends() {
    let mut manifest = Manifest::for_test();
    for spec in [
        venue(Exchange::Kraken, &btc()),
        venue(
            Exchange::Coinbase,
            &MarketId::parse("coinbase:EURC-USDC").unwrap(),
        ),
    ] {
        manifest.venues.insert(spec.id.clone(), spec);
    }
    let log = Arc::new(Logger::new(Box::new(SystemTime::now), Box::new(io::sink())));
    let node_log::Setup {
        effects,
        records,
        mut queue,
        ..
    } = node_log::setup(&log, 1 << 20, &manifest);
    let store: Arc<StateStore> = Arc::clone(&effects.state);
    let mut reader = store.subscribe(&btc()).unwrap();
    // The start's own path: every task the manifest leads to, built
    // through a map where only kraken has an adapter.
    let only_kraken = |exchange| (exchange == Exchange::Kraken).then_some(scripted as Factory);
    let build: BuildFn = Box::new(move |id, input| spec(id, input, &records, only_kraken));
    let ingest = Modules::of(&[Module::Ingest, Module::Record]);
    let (built, not_built) = build_tasks(&build, &manifest, &ingest).unwrap();
    let kraken = TaskId::ingest_venue(&VenueId::parse("kraken").unwrap());
    let coinbase = TaskId::ingest_venue(&VenueId::parse("coinbase").unwrap());
    assert_eq!(built.keys().collect::<Vec<_>>(), [&kraken]);
    assert_eq!(
        not_built,
        [coinbase],
        "the venue with no adapter gets no task"
    );
    let (mut supervisor, _handle) = Supervisor::new(effects);
    for task in built.into_values() {
        supervisor.register(task).unwrap();
    }
    tokio::spawn(supervisor.run());

    let live = Queued::Status(Status::Live);
    let excluded = Queued::Status(Status::Excluded(Reason::Disconnected));
    let first = [Queued::Status(Status::Syncing), live, Queued::Raw];
    assert_eq!(next(&mut queue, 3).await, first);
    assert_eq!(reader.latest().status(), Status::Live, "a reader sees it");

    // An error: the markets are set aside, and the next run is a new
    // adapter that publishes again.
    END.notify_one();
    let second = [excluded, Queued::Status(Status::Live), Queued::Raw];
    assert_eq!(next(&mut queue, 3).await, second);

    // A panic sets them aside too.
    END.notify_one();
    let third = [
        Queued::Status(Status::Excluded(Reason::Disconnected)),
        Queued::Status(Status::Live),
        Queued::Raw,
    ];
    assert_eq!(next(&mut queue, 3).await, third);
    assert_eq!(BUILT.load(Ordering::SeqCst), 3, "one adapter per start");
}

#[test]
fn an_evm_chain_task_is_no_one_venue_adapter() {
    let base = ChainSpec {
        name: ChainName::parse("base").unwrap(),
        kind: ChainKind::Evm,
        chain_id: Some(8453),
        confirmations: 3,
        undo_depth: 64,
        poll_secs: None,
        data_fee: DataFee::OpStack,
        gas_asset: AssetId::parse("ETH").unwrap(),
    };
    let input = IngestInput {
        chain: Some(base.clone()),
        venues: vec![venue(Exchange::Kraken, &btc())],
    };
    let (records, _queued) = crate::records::queue(
        1 << 20,
        UnixMicros(1),
        Arc::new(crate::records::drops::fake::Kept::default()),
    );
    let any = |_| Some(scripted as Factory);
    let id = TaskId::ingest_chain(&base.name);
    assert!(spec(&id, &input, &records, any).is_none());
    let two = IngestInput {
        chain: None,
        venues: vec![venue(Exchange::Kraken, &btc()); 2],
    };
    assert!(spec(&id, &two, &records, any).is_none(), "nor two venues");
}

#[test]
fn no_exchange_has_an_adapter_yet() {
    assert!(Exchange::ALL.into_iter().all(|e| factory(e).is_none()));
}
