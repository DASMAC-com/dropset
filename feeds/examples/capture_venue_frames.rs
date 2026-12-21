//! Capture raw public frames from Kraken and Coinbase, so the wire-level facts
//! the venue docs leave unstated can be read off real messages, and so the
//! frames can be replayed as the node's test fixtures (`node/tests/fixtures/ws/`,
//! whose README says what each file holds).
//!
//! ```sh
//! cargo run -p dropset-feeds --features http --example capture_venue_frames -- \
//!   --out target/ws-capture --feed kraken_trade --feed coinbase_market_trades \
//!   [--updates 200] [--minutes 10]
//! cargo run -p dropset-feeds --features http --example capture_venue_frames -- \
//!   --out target/ws-capture --listings
//! ```
//!
//! Each `--feed` names one socket from `feeds()`; the named sockets open at
//! once, so their files cover the same window. A run opens at most one socket
//! per venue, which keeps every run far under the venues' connection limits
//! (Kraken allows about 150 connects per 10 minutes per address).
//!
//! - Kraken WebSocket v2: `book` at depth 10 and at depth 100 (a `book`
//!   message names its symbol but not its depth, so one socket carrying both
//!   would be ambiguous), `trade` with its snapshot, the `instrument` listing,
//!   and a `trade` subscribe for a pair that does not exist.
//! - Coinbase Advanced Trade: `level2` with `heartbeats`, `market_trades` with
//!   `heartbeats` (a quiet channel alone is closed by the venue), and a
//!   `market_trades` subscribe for a product that does not exist. One channel
//!   per subscribe message, all sent as soon as the socket opens.
//!
//! `--listings` instead makes the REST listing calls, one row per reply:
//! Kraken's `AssetPairs` for its pairs and Coinbase's public product reply for
//! each product.
//!
//! Every frame or reply is written as one line,
//! `<receive unix micros>\t<text>`, the text byte for byte as received. A
//! counting socket stops once each of its products has seen `--updates`
//! update messages, a one-shot socket at the first frame its stop accepts, and
//! every socket once `--minutes` have passed (Coinbase answers an unknown
//! product with no `error` frame, so its refusal feed always runs the window).
//! No API key, no authenticated channel, no reconnect: a socket that closes or
//! errors ends that feed's capture, and the error is reported, the run then
//! exiting non-zero. The handshake sends only the headers the WebSocket
//! upgrade requires.

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{bail, Context, Result};
use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Value};
use tokio::io::AsyncWriteExt;
use tokio_tungstenite::tungstenite::Message;

/// When a socket's capture ends, besides the window.
#[derive(Clone, Copy)]
enum Stop {
    /// Once every product has seen the target count of update messages on
    /// this Kraken channel.
    KrakenUpdates(&'static str),
    /// Once every product has seen the target count of update events on this
    /// Coinbase channel (`l2_data`, `market_trades`).
    CoinbaseUpdates(&'static str),
    /// At the first frame this predicate accepts.
    First(fn(&Value) -> bool),
}

/// One socket: where it connects, what it subscribes, and when it stops.
struct Feed {
    name: &'static str,
    url: &'static str,
    products: &'static [&'static str],
    subscribe: Vec<Value>,
    stop: Stop,
}

const KRAKEN_URL: &str = "wss://ws.kraken.com/v2";
const KRAKEN_SYMBOLS: &[&str] = &["EURC/USD", "EURC/EUR", "TGBP/USD"];
const KRAKEN_REST_PAIRS: &str = "EURCUSD,EURCEUR,TGBPUSD";
const COINBASE_URL: &str = "wss://advanced-trade-ws.coinbase.com";
const COINBASE_PRODUCTS: &[&str] = &["EURC-USDC", "TGBP-USDC"];
/// The level-2 file the 2026-11-25 capture took, on two more products.
const COINBASE_BOOK_PRODUCTS: &[&str] = &["EURC-USDC", "TGBP-USDC", "XSGD-USDC", "AUDD-USDC"];
const KRAKEN_MISSING: &[&str] = &["NOSUCH/USD"];
const COINBASE_MISSING: &[&str] = &["NOSUCH-USDC"];

fn kraken(channel: &str, params: Value) -> Value {
    let mut params = params;
    params["channel"] = json!(channel);
    json!({"method": "subscribe", "params": params})
}

fn coinbase(channel: &str, products: &[&str]) -> Value {
    json!({"type": "subscribe", "product_ids": products, "channel": channel})
}

/// A refusal: Kraken's failed acknowledgement, or Coinbase's `error` frame.
fn refused(frame: &Value) -> bool {
    frame["success"] == false || frame["type"] == "error"
}

fn instrument_snapshot(frame: &Value) -> bool {
    frame["channel"] == "instrument" && frame["type"] == "snapshot"
}

fn feeds() -> Vec<Feed> {
    let book = |depth: u32| {
        kraken(
            "book",
            json!({"symbol": KRAKEN_SYMBOLS, "depth": depth, "snapshot": true}),
        )
    };
    vec![
        Feed {
            name: "kraken_book_depth10",
            url: KRAKEN_URL,
            products: KRAKEN_SYMBOLS,
            subscribe: vec![book(10)],
            stop: Stop::KrakenUpdates("book"),
        },
        Feed {
            name: "kraken_book_depth100",
            url: KRAKEN_URL,
            products: KRAKEN_SYMBOLS,
            subscribe: vec![book(100)],
            stop: Stop::KrakenUpdates("book"),
        },
        Feed {
            name: "kraken_trade",
            url: KRAKEN_URL,
            products: KRAKEN_SYMBOLS,
            subscribe: vec![kraken(
                "trade",
                json!({"symbol": KRAKEN_SYMBOLS, "snapshot": true}),
            )],
            stop: Stop::KrakenUpdates("trade"),
        },
        Feed {
            name: "kraken_instrument",
            url: KRAKEN_URL,
            products: &[],
            subscribe: vec![kraken("instrument", json!({"snapshot": true}))],
            stop: Stop::First(instrument_snapshot),
        },
        Feed {
            name: "kraken_trade_refused",
            url: KRAKEN_URL,
            products: &[],
            subscribe: vec![kraken("trade", json!({"symbol": KRAKEN_MISSING}))],
            stop: Stop::First(refused),
        },
        Feed {
            name: "coinbase_level2",
            url: COINBASE_URL,
            products: COINBASE_PRODUCTS,
            subscribe: vec![
                coinbase("level2", COINBASE_PRODUCTS),
                coinbase("heartbeats", COINBASE_PRODUCTS),
            ],
            stop: Stop::CoinbaseUpdates("l2_data"),
        },
        Feed {
            name: "coinbase_advanced_trade_level2",
            url: COINBASE_URL,
            products: COINBASE_BOOK_PRODUCTS,
            subscribe: vec![
                coinbase("level2", COINBASE_BOOK_PRODUCTS),
                coinbase("heartbeats", COINBASE_BOOK_PRODUCTS),
            ],
            stop: Stop::CoinbaseUpdates("l2_data"),
        },
        Feed {
            name: "coinbase_market_trades",
            url: COINBASE_URL,
            products: COINBASE_PRODUCTS,
            subscribe: vec![
                coinbase("market_trades", COINBASE_PRODUCTS),
                coinbase("heartbeats", COINBASE_PRODUCTS),
            ],
            stop: Stop::CoinbaseUpdates("market_trades"),
        },
        Feed {
            name: "coinbase_market_trades_refused",
            url: COINBASE_URL,
            products: &[],
            subscribe: vec![coinbase("market_trades", COINBASE_MISSING)],
            stop: Stop::First(refused),
        },
    ]
}

/// The products a frame carries updates for, one entry per product per update
/// message or event (not per level or print), so the count is "updates per
/// product".
fn updated_products(stop: Stop, frame: &Value) -> Vec<String> {
    let text = |v: &Value| v.as_str().map(str::to_owned);
    let items = |v: &Value| v.as_array().cloned().unwrap_or_default();
    match stop {
        Stop::KrakenUpdates(channel) => {
            if frame["channel"] != channel || frame["type"] != "update" {
                return Vec::new();
            }
            // A `trade` update carries one `data` entry per print.
            let symbols: BTreeSet<String> = items(&frame["data"])
                .iter()
                .filter_map(|d| text(&d["symbol"]))
                .collect();
            symbols.into_iter().collect()
        }
        Stop::CoinbaseUpdates(channel) => {
            if frame["channel"] != channel {
                return Vec::new();
            }
            let updates = items(&frame["events"])
                .into_iter()
                .filter(|e| e["type"] == "update");
            // A `level2` event names its product; a `market_trades` event
            // carries prints, each naming its own.
            updates
                .flat_map(|e| match text(&e["product_id"]) {
                    Some(product) => vec![product],
                    None => {
                        let products: BTreeSet<String> = items(&e["trades"])
                            .iter()
                            .filter_map(|t| text(&t["product_id"]))
                            .collect();
                        products.into_iter().collect()
                    }
                })
                .collect()
        }
        Stop::First(_) => Vec::new(),
    }
}

fn unix_micros() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_micros())
        .unwrap_or(0)
}

/// One `<micros>\t<text>` row; a text with a line break cannot be one row.
fn row(name: &str, text: &str) -> Result<String> {
    if text.contains('\n') {
        bail!("{name}: the text spans lines; the one-line format cannot hold it");
    }
    Ok(format!("{}\t{text}\n", unix_micros()))
}

struct Outcome {
    frames: usize,
    counts: BTreeMap<String, usize>,
    ended_by: String,
}

async fn capture(feed: Feed, dir: PathBuf, target: usize, window: Duration) -> Result<Outcome> {
    let (mut socket, _) = tokio_tungstenite::connect_async(feed.url)
        .await
        .with_context(|| format!("{}: connect {}", feed.name, feed.url))?;
    // Created after the connect, so a refused connect leaves no empty file.
    let path = dir.join(format!("{}.raw.tsv", feed.name));
    let mut out = tokio::fs::File::create(&path)
        .await
        .with_context(|| format!("create {}", path.display()))?;
    for message in &feed.subscribe {
        socket.send(Message::text(message.to_string())).await?;
    }

    let mut counts: BTreeMap<String, usize> =
        feed.products.iter().map(|p| ((*p).to_owned(), 0)).collect();
    let mut frames = 0;
    let deadline = tokio::time::Instant::now() + window;
    let ended_by = loop {
        let next = match tokio::time::timeout_at(deadline, socket.next()).await {
            Err(_) => break format!("{} minute window elapsed", window.as_secs() / 60),
            Ok(None) => break "socket ended".to_owned(),
            Ok(Some(Err(e))) => break format!("socket error: {e}"),
            Ok(Some(Ok(message))) => message,
        };
        let text = match next {
            Message::Text(text) => text.to_string(),
            // None of these feeds sends binary; a lossy decode would break
            // the byte-for-byte promise, so stop rather than record it.
            Message::Binary(_) => break "unexpected binary frame".to_owned(),
            Message::Close(frame) => break format!("server closed: {frame:?}"),
            // tungstenite answers pings itself.
            Message::Ping(_) | Message::Pong(_) | Message::Frame(_) => continue,
        };
        out.write_all(row(feed.name, &text)?.as_bytes()).await?;
        frames += 1;
        let Ok(frame) = serde_json::from_str::<Value>(&text) else {
            continue;
        };
        if let Stop::First(accept) = feed.stop {
            if accept(&frame) {
                break "stop frame received".to_owned();
            }
            continue;
        }
        for product in updated_products(feed.stop, &frame) {
            *counts.entry(product).or_default() += 1;
        }
        if feed
            .products
            .iter()
            .all(|p| counts.get(*p).copied().unwrap_or(0) >= target)
        {
            break format!("{target} updates per product reached");
        }
    };
    out.flush().await?;
    let _ = socket.close(None).await;
    Ok(Outcome {
        frames,
        counts,
        ended_by,
    })
}

/// The REST listing replies, one file per reply, each one row.
async fn listings(dir: &Path) -> Result<()> {
    let mut calls = vec![(
        "kraken_asset_pairs".to_owned(),
        format!("https://api.kraken.com/0/public/AssetPairs?pair={KRAKEN_REST_PAIRS}"),
    )];
    for product in COINBASE_PRODUCTS {
        calls.push((
            format!(
                "coinbase_product_{}",
                product.to_lowercase().replace('-', "_")
            ),
            format!("https://api.coinbase.com/api/v3/brokerage/market/products/{product}"),
        ));
    }
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(30))
        .build()?;
    for (name, url) in calls {
        let reply = client.get(&url).send().await?;
        let status = reply.status();
        if !status.is_success() {
            bail!("{name}: HTTP {status} from {url}; a failed reply is no listing");
        }
        let body = reply.text().await?;
        let path = dir.join(format!("{name}.raw.tsv"));
        tokio::fs::write(&path, row(&name, &body)?).await?;
        println!(
            "{name}: HTTP {status}, {} bytes -> {}",
            body.len(),
            path.display()
        );
    }
    Ok(())
}

struct Args {
    out: PathBuf,
    updates: usize,
    minutes: u64,
    feeds: Vec<String>,
    listings: bool,
}

fn parse_args() -> Result<Args> {
    let mut args = Args {
        out: PathBuf::from("target/ws-capture"),
        updates: 200,
        minutes: 10,
        feeds: Vec::new(),
        listings: false,
    };
    let mut argv = std::env::args().skip(1);
    while let Some(flag) = argv.next() {
        if flag == "--listings" {
            args.listings = true;
            continue;
        }
        let value = argv
            .next()
            .with_context(|| format!("{flag} needs a value"))?;
        match flag.as_str() {
            "--out" => args.out = PathBuf::from(value),
            "--updates" => args.updates = value.parse()?,
            "--minutes" => args.minutes = value.parse()?,
            "--feed" => args.feeds.push(value),
            other => bail!("unknown flag {other}"),
        }
    }
    if args.feeds.is_empty() == !args.listings {
        bail!("name one or more --feed, or --listings alone");
    }
    Ok(args)
}

/// The named feeds, refusing an unknown name, a name given twice and a second
/// socket on a venue.
fn chosen(names: &[String]) -> Result<Vec<Feed>> {
    let mut all = feeds();
    let mut picked: Vec<Feed> = Vec::new();
    for name in names {
        if picked.iter().any(|f| f.name == name) {
            bail!("{name} is named twice");
        }
        let at = all
            .iter()
            .position(|f| f.name == name)
            .with_context(|| format!("unknown feed {name}"))?;
        let feed = all.remove(at);
        if let Some(other) = picked.iter().find(|f| f.url == feed.url) {
            bail!(
                "{name} and {} share a venue: one socket per venue per run",
                other.name
            );
        }
        picked.push(feed);
    }
    Ok(picked)
}

/// Prints one feed's outcome; false when it failed.
fn report(dir: &Path, name: &str, result: Result<Outcome>) -> bool {
    match result {
        Ok(o) => println!(
            "{name}: {} frames, {:?}, ended: {} -> {}",
            o.frames,
            o.counts,
            o.ended_by,
            dir.join(format!("{name}.raw.tsv")).display()
        ),
        Err(e) => {
            println!("{name}: FAILED {e:#}");
            return false;
        }
    }
    true
}

#[tokio::main]
async fn main() -> Result<()> {
    let args = parse_args()?;
    tokio::fs::create_dir_all(&args.out).await?;
    if args.listings {
        return listings(&args.out).await;
    }
    let window = Duration::from_secs(
        args.minutes
            .checked_mul(60)
            .context("--minutes is too large")?,
    );
    let mut tasks = Vec::new();
    for feed in chosen(&args.feeds)? {
        let name = feed.name;
        let task = capture(feed, args.out.clone(), args.updates, window);
        tasks.push((name, tokio::spawn(task)));
    }
    let mut failed = 0;
    for (name, task) in tasks {
        let result = task.await.map_err(anyhow::Error::from).and_then(|r| r);
        if !report(&args.out, name, result) {
            failed += 1;
        }
    }
    if failed > 0 {
        bail!("{failed} feed(s) failed");
    }
    Ok(())
}
