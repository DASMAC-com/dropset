// cspell:word descr
// cspell:word oflags
// cspell:word ordertype

//! The order probe: an attended tool that asks each exchange to preview an
//! order and places none. It shows whether Kraken accepts each fee-token
//! flag, what fee Coinbase states, and how a smallest size or smallest
//! value is judged on the order as sent. It is not a command of the node
//! and nothing in the node calls it (`docs/node/settings.md`, "The order
//! probe").
//!
//! It signs with the node's own signer, `src/secrets/sign.rs`, compiled in by
//! path, as the fee probe does; the credential types below copy the node's.
//!
//! ```text
//! cargo run -p dropset-node --example order_probe -- --help
//! cargo run -p dropset-node --example order_probe -- --kraken-key <path> \
//!     --kraken-pair <pair> --coinbase-key <path> --coinbase-product <product>
//! ```

#[path = "../src/secrets/sign.rs"]
mod sign;

use std::fmt;
use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use reqwest::header::{ACCEPT, AUTHORIZATION, CONTENT_TYPE};
use reqwest::{Client, Method, Request, StatusCode};
use secrecy::zeroize::Zeroizing;
use secrecy::{SecretBox, SecretSlice, SecretString};
use serde_json::{json, Map, Value};

use sign::{SignError, UnixSecs};

const KRAKEN_BASE: &str = "https://api.kraken.com";
const KRAKEN_ORDER_PATH: &str = "/0/private/AddOrder";
const COINBASE_HOST: &str = "api.coinbase.com";
const COINBASE_PREVIEW_PATH: &str = "/api/v3/brokerage/orders/preview";
const COINBASE_PRODUCT_PATH: &str = "/api/v3/brokerage/market/products";
/// Kraken's two fee flags: the fee in base, and the fee in quote.
const KRAKEN_FEE_FLAGS: [&str; 2] = ["fcib", "fciq"];
const JSON: &str = "application/json";
/// How long one call may take, connecting included, before it fails.
const CALL_TIMEOUT_SECS: u64 = 30;
/// The wait between two Kraken previews, kept under its rate counter.
const KRAKEN_PAUSE_MILLIS: u64 = 1_000;
/// The largest number of decimals a listed figure may carry.
const MAX_SCALE: u32 = 18;

/// Kraken's API key pair, as the node holds it (`src/secrets/mod.rs`).
#[derive(Debug)]
pub struct KrakenCredentials {
    key_id: SecretString,
    secret: SecretSlice<u8>,
}

impl KrakenCredentials {
    fn new(key_id: SecretString, secret: SecretSlice<u8>) -> KrakenCredentials {
        KrakenCredentials { key_id, secret }
    }
}

/// Coinbase's Ed25519 API key pair, as the node holds it.
#[derive(Debug)]
pub struct CoinbaseCredentials {
    key_id: SecretString,
    secret: SecretBox<[u8; 64]>,
}

impl CoinbaseCredentials {
    fn new(key_id: SecretString, secret: SecretBox<[u8; 64]>) -> CoinbaseCredentials {
        CoinbaseCredentials { key_id, secret }
    }
}

/// Standard base64 into a buffer wiped when it drops.
fn decode(value: &str) -> Option<Zeroizing<Vec<u8>>> {
    let mut bytes = Zeroizing::new(Vec::new());
    STANDARD.decode_vec(value, &mut bytes).ok()?;
    Some(bytes)
}

fn key_id(value: &str) -> Result<SecretString, String> {
    if value.bytes().all(|b| b.is_ascii_graphic()) {
        Ok(SecretString::from(value))
    } else {
        Err("the key id must be printable ASCII with no spaces".to_owned())
    }
}

/// Kraken's secret: standard base64 decoding to at least one byte.
fn kraken_secret(value: &str) -> Result<SecretSlice<u8>, String> {
    match decode(value) {
        Some(bytes) if !bytes.is_empty() => Ok(SecretSlice::from(bytes.to_vec())),
        _ => Err("the Kraken secret must be standard base64".to_owned()),
    }
}

/// Coinbase's secret: standard base64 decoding to exactly 64 bytes.
fn coinbase_secret(value: &str) -> Result<SecretBox<[u8; 64]>, String> {
    SecretBox::try_init_with(|| {
        let bytes = decode(value).ok_or(())?;
        <[u8; 64]>::try_from(bytes.as_slice()).map_err(drop)
    })
    .map_err(|()| "the Coinbase secret must be a base64 Ed25519 key of 64 bytes".to_owned())
}

/// A key file's two lines: the key id, then the secret, with nothing after
/// but blank lines. No error carries any of the file's text.
fn key_lines(text: &str) -> Result<(&str, &str), String> {
    let mut lines = text.lines().map(str::trim);
    let id = lines.next().filter(|l| !l.is_empty());
    let secret = lines.next().filter(|l| !l.is_empty());
    match (id, secret) {
        (None, _) => Err("the first line holds no key id".to_owned()),
        (_, None) => Err("the second line holds no secret".to_owned()),
        _ if lines.any(|l| !l.is_empty()) => Err("a line follows the secret".to_owned()),
        (Some(id), Some(secret)) => Ok((id, secret)),
    }
}

fn kraken_keys(text: &str) -> Result<KrakenCredentials, String> {
    let (id, secret) = key_lines(text)?;
    Ok(KrakenCredentials::new(key_id(id)?, kraken_secret(secret)?))
}

fn coinbase_keys(text: &str) -> Result<CoinbaseCredentials, String> {
    let (id, secret) = key_lines(text)?;
    Ok(CoinbaseCredentials::new(
        key_id(id)?,
        coinbase_secret(secret)?,
    ))
}

/// The key file's text, read into a buffer sized from the file's length
/// first, so no growth leaves a copy behind that is never wiped, and wiped
/// when it drops.
fn read_key_file(path: &Path) -> io::Result<Zeroizing<String>> {
    let mut file = fs::File::open(path)?;
    let len = usize::try_from(file.metadata()?.len()).unwrap_or(0);
    let mut text = Zeroizing::new(String::with_capacity(len.saturating_add(1)));
    file.read_to_string(&mut text)?;
    Ok(text)
}

/// A non-negative decimal, `units` × 10^-`scale`: the node allows no
/// floating point (`Cargo.toml`, `[lints.clippy]`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Dec {
    units: u128,
    scale: u32,
}

impl Dec {
    /// Plain decimal text: digits with at most one `.`, no sign.
    fn parse(text: &str) -> Option<Dec> {
        let (whole, fraction) = text.split_once('.').unwrap_or((text, ""));
        let digits = format!("{whole}{fraction}");
        if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        let scale = u32::try_from(fraction.len())
            .ok()
            .filter(|s| *s <= MAX_SCALE)?;
        Some(Dec {
            units: digits.parse().ok()?,
            scale,
        })
    }

    /// One unit at `scale` decimals.
    fn step(scale: u32) -> Option<Dec> {
        (scale <= MAX_SCALE).then_some(Dec { units: 1, scale })
    }

    /// The units at a scale no smaller than this one's.
    fn at(self, scale: u32) -> Option<u128> {
        10u128
            .checked_pow(scale.checked_sub(self.scale)?)?
            .checked_mul(self.units)
    }

    /// `self` less `other`, when that is above zero.
    fn minus(self, other: Dec) -> Option<Dec> {
        let scale = self.scale.max(other.scale);
        let units = self.at(scale)?.checked_sub(other.at(scale)?)?;
        (units > 0).then_some(Dec { units, scale })
    }

    /// `self` × `percent` / 100, exactly.
    fn percent(self, percent: u128) -> Option<Dec> {
        Some(Dec {
            units: self.units.checked_mul(percent)?,
            scale: self.scale.checked_add(2)?,
        })
    }

    /// `self` rounded to a multiple of `step`, down or up, when above zero.
    fn round_to(self, step: Dec, up: bool) -> Option<Dec> {
        let scale = self.scale.max(step.scale);
        let (value, step) = (self.at(scale)?, step.at(scale)?);
        let count = if up {
            value.checked_div(step)? + u128::from(value % step != 0)
        } else {
            value.checked_div(step)?
        };
        let units = count.checked_mul(step)?;
        (units > 0).then_some(Dec { units, scale })
    }
}

impl fmt::Display for Dec {
    /// The shortest text: no trailing zero after the point.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let scale = self.scale as usize;
        let digits = format!("{:0>width$}", self.units, width = scale + 1);
        let (whole, fraction) = digits.split_at(digits.len() - scale);
        match fraction.trim_end_matches('0') {
            "" => write!(f, "{whole}"),
            fraction => write!(f, "{whole}.{fraction}"),
        }
    }
}

/// What a venue's public listing says of one product.
#[derive(Debug, PartialEq, Eq)]
struct Listing {
    min_size: Dec,
    min_value: Dec,
    size_step: Dec,
    price_step: Dec,
    last: Dec,
}

fn decimal(entry: &Value, key: &str) -> Result<Dec, String> {
    entry
        .get(key)
        .and_then(Value::as_str)
        .and_then(Dec::parse)
        .ok_or_else(|| format!("{key} is absent or not a decimal"))
}

/// Kraken's one-pair `result`, or its in-band error list.
fn kraken_result(body: &Value) -> Result<&Value, String> {
    let errors = in_band_codes(body, "error");
    if !errors.is_empty() {
        return Err(errors.join("; "));
    }
    body.get("result")
        .and_then(Value::as_object)
        .and_then(|pairs| pairs.values().next())
        .ok_or_else(|| "the result names no pair".to_owned())
}

/// From Kraken's `AssetPairs` and `Ticker` answers for one pair.
fn kraken_listing(pairs: &Value, ticker: &Value) -> Result<Listing, String> {
    let pair = kraken_result(pairs)?;
    let lot = pair.get("lot_decimals").and_then(Value::as_u64);
    let size_step = lot
        .and_then(|lot| Dec::step(u32::try_from(lot).ok()?))
        .ok_or("lot_decimals is absent or too large")?;
    let last = kraken_result(ticker)?
        .pointer("/c/0")
        .and_then(Value::as_str)
        .and_then(Dec::parse)
        .ok_or("the ticker's last trade is absent or not a decimal")?;
    Ok(Listing {
        min_size: decimal(pair, "ordermin")?,
        min_value: decimal(pair, "costmin")?,
        size_step,
        price_step: decimal(pair, "tick_size")?,
        last,
    })
}

/// From Coinbase's public product answer.
fn coinbase_listing(product: &Value) -> Result<Listing, String> {
    Ok(Listing {
        min_size: decimal(product, "base_min_size")?,
        min_value: decimal(product, "quote_min_size")?,
        size_step: decimal(product, "base_increment")?,
        price_step: decimal(product, "price_increment")?,
        last: decimal(product, "price")?,
    })
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Side {
    Buy,
    Sell,
}

impl Side {
    /// The side in lower case, as Kraken takes it and every line prints it.
    fn name(self) -> &'static str {
        match self {
            Side::Buy => "buy",
            Side::Sell => "sell",
        }
    }

    fn coinbase(self) -> &'static str {
        match self {
            Side::Buy => "BUY",
            Side::Sell => "SELL",
        }
    }

    /// A limit price away from the market: a buy 5% under the last trade,
    /// a sell 5% over it, on the price step.
    fn price(self, listing: &Listing) -> Option<Dec> {
        match self {
            Side::Buy => listing
                .last
                .percent(95)?
                .round_to(listing.price_step, false),
            Side::Sell => listing
                .last
                .percent(105)?
                .round_to(listing.price_step, true),
        }
    }
}

/// The smallest size on the size step whose value at `price` reaches the
/// listing's smallest value.
fn value_size(listing: &Listing, price: Dec) -> Option<Dec> {
    let step = listing.size_step;
    let per_step = Dec {
        units: step.units.checked_mul(price.units)?,
        scale: step.scale.checked_add(price.scale)?,
    };
    let scale = per_step.scale.max(listing.min_value.scale);
    let count = listing
        .min_value
        .at(scale)?
        .div_ceil(per_step.at(scale).filter(|u| *u > 0)?);
    Some(Dec {
        units: count.checked_mul(step.units)?,
        scale: step.scale,
    })
}

/// The four sizes a side previews, each named; `None` where a size is not
/// above zero or cannot be worked out.
fn sizes(listing: &Listing, price: Dec) -> [(&'static str, Option<Dec>); 4] {
    let positive = |size: Option<Dec>| size.filter(|s| s.units > 0);
    let under = |size: Option<Dec>| size?.minus(listing.size_step);
    let by_size = positive(Some(listing.min_size));
    let by_value = positive(value_size(listing, price));
    [
        ("smallest size", by_size),
        ("under smallest size", under(by_size)),
        ("smallest value", by_value),
        ("under smallest value", under(by_value)),
    ]
}

/// One preview's order: a post-only limit order.
#[derive(Clone, Copy, Debug)]
struct Order<'a> {
    product: &'a str,
    side: Side,
    size: Dec,
    price: Dec,
}

/// What a call answered: its HTTP status and its raw body.
#[derive(Debug)]
pub struct Answer {
    pub status: StatusCode,
    pub body: String,
}

/// Why a call has no answer. None carries a URL or a header.
#[derive(Debug)]
pub enum ProbeError {
    Sign(SignError),
    Build(reqwest::Error),
    Send(reqwest::Error),
    /// The probe's own guard: a Kraken order body without `validate`.
    NotValidate,
}

impl fmt::Display for ProbeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ProbeError::Sign(error) => write!(f, "cannot sign: {error}"),
            ProbeError::Build(error) => write!(f, "cannot build the request: {error}"),
            ProbeError::Send(error) => write!(f, "no answer: {error}"),
            ProbeError::NotValidate => write!(f, "refused by the probe: no validate flag"),
        }
    }
}

impl From<SignError> for ProbeError {
    fn from(error: SignError) -> ProbeError {
        ProbeError::Sign(error)
    }
}

/// Kraken nonces: the wall clock in microseconds, kept strictly increasing
/// across the calls of one run.
#[derive(Debug, Default)]
pub struct Nonces {
    last: u64,
}

impl Nonces {
    pub fn take(&mut self) -> u64 {
        let micros = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |since| {
                u64::try_from(since.as_micros()).unwrap_or(u64::MAX)
            });
        let nonce = micros.max(self.last.saturating_add(1));
        self.last = nonce;
        nonce
    }
}

fn now() -> UnixSecs {
    UnixSecs(
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |since| since.as_secs()),
    )
}

/// The fields of a Kraken `AddOrder` that only validates: `fee_flag` is
/// `fcib` or `fciq`.
fn kraken_order_fields(order: &Order, fee_flag: &str) -> Map<String, Value> {
    let mut fields = Map::new();
    for (key, value) in [
        ("ordertype", "limit".into()),
        ("type", order.side.name().into()),
        ("volume", order.size.to_string().into()),
        ("pair", order.product.into()),
        ("price", order.price.to_string().into()),
        ("oflags", format!("post,{fee_flag}").into()),
        ("validate", true.into()),
    ] {
        fields.insert(key.to_owned(), value);
    }
    fields
}

/// A signed Kraken `AddOrder`. The guard: it is refused unless the body
/// about to be signed carries `validate` as `true`, so no call this probe
/// makes can place an order.
fn kraken_order_request(
    client: &Client,
    credentials: &KrakenCredentials,
    mut fields: Map<String, Value>,
    nonce: u64,
) -> Result<Request, ProbeError> {
    fields.insert("nonce".to_owned(), nonce.into());
    let body = Value::Object(fields).to_string();
    let validates = serde_json::from_str::<Value>(&body)
        .is_ok_and(|sent| sent.get("validate") == Some(&Value::Bool(true)));
    if !validates {
        return Err(ProbeError::NotValidate);
    }
    let auth = credentials.sign(KRAKEN_ORDER_PATH, nonce, &body)?;
    client
        .post(format!("{KRAKEN_BASE}{KRAKEN_ORDER_PATH}"))
        .header("API-Key", auth.api_key)
        .header("API-Sign", auth.api_sign)
        .header(CONTENT_TYPE, JSON)
        .header(ACCEPT, JSON)
        .body(body)
        .build()
        .map_err(|error| ProbeError::Build(error.without_url()))
}

/// The body of a Coinbase order preview, sized in base.
fn coinbase_preview_body(order: &Order) -> Value {
    json!({
        "order_configuration": {"limit_limit_gtc": {
            "base_size": order.size.to_string(),
            "limit_price": order.price.to_string(),
            "post_only": true,
        }},
        "product_id": order.product,
        "side": order.side.coinbase(),
    })
}

/// A signed Coinbase order preview, which places nothing.
fn coinbase_preview_request(
    client: &Client,
    credentials: &CoinbaseCredentials,
    order: &Order,
    now: UnixSecs,
) -> Result<Request, ProbeError> {
    let auth = credentials.jwt("POST", COINBASE_HOST, COINBASE_PREVIEW_PATH, now)?;
    client
        .post(format!("https://{COINBASE_HOST}{COINBASE_PREVIEW_PATH}"))
        .header(AUTHORIZATION, auth)
        .header(CONTENT_TYPE, JSON)
        .header(ACCEPT, JSON)
        .body(coinbase_preview_body(order).to_string())
        .build()
        .map_err(|error| ProbeError::Build(error.without_url()))
}

async fn send(client: &Client, request: Request) -> Result<Answer, ProbeError> {
    let response = client
        .execute(request)
        .await
        .map_err(|error| ProbeError::Send(error.without_url()))?;
    let status = response.status();
    let body = response
        .text()
        .await
        .map_err(|error| ProbeError::Send(error.without_url()))?;
    Ok(Answer { status, body })
}

/// A public, unsigned read; the error carries no URL and no body.
async fn public_read(client: &Client, url: String) -> Result<Value, String> {
    let request = client
        .request(Method::GET, url)
        .header(ACCEPT, JSON)
        .build()
        .map_err(|error| error.without_url().to_string())?;
    let answer = send(client, request).await.map_err(|e| e.to_string())?;
    if !answer.status.is_success() {
        return Err(format!("HTTP {}", answer.status.as_u16()));
    }
    serde_json::from_str(&answer.body).map_err(|_| NOT_JSON.to_owned())
}

/// A string as its raw text, each control character replaced by `?` so an
/// answer cannot drive the terminal.
fn show(value: Option<&Value>) -> String {
    match value {
        None => "absent".to_owned(),
        Some(Value::String(text)) => text
            .chars()
            .map(|c| if c.is_control() { '?' } else { c })
            .collect(),
        Some(_) => "not a string".to_owned(),
    }
}

fn in_band_codes(body: &Value, key: &str) -> Vec<String> {
    body.get(key)
        .and_then(Value::as_array)
        .map(|codes| codes.iter().map(|c| show(Some(c))).collect())
        .unwrap_or_default()
}

/// What a preview's answer says: accepted, or refused with its codes; and
/// the fee's amount when the answer states it. Neither venue's answer
/// names the fee's token, so no line can.
#[derive(Debug, PartialEq, Eq)]
struct Verdict {
    refusal: Option<Vec<String>>,
    fee: Option<String>,
}

/// Refused when `codes` holds any.
fn verdict(codes: Vec<String>, fee: Option<String>) -> Verdict {
    Verdict {
        refusal: (!codes.is_empty()).then_some(codes),
        fee,
    }
}

/// The codes a failed HTTP status leads with; none on a success.
fn status_codes(answer: &Answer) -> Vec<String> {
    if answer.status.is_success() {
        Vec::new()
    } else {
        vec![format!("HTTP {}", answer.status.as_u16())]
    }
}

const NOT_JSON: &str = "the body is not JSON";

/// Kraken: accepted on a success with an empty or absent `error` list and
/// a `result` that is not null. A validate answer states no fee.
fn kraken_verdict(answer: &Answer) -> Verdict {
    let mut codes = status_codes(answer);
    match serde_json::from_str::<Value>(&answer.body) {
        Err(_) => codes.push(NOT_JSON.to_owned()),
        Ok(body) => {
            let errors = in_band_codes(&body, "error");
            if errors.is_empty() && body.get("result").is_none_or(Value::is_null) {
                codes.push("no result".to_owned());
            }
            codes.extend(errors);
        }
    }
    verdict(codes, None)
}

/// Coinbase: accepted on a success whose `errs` is an empty list, so a
/// body that is not a preview is refused; a failed status's code is its
/// `error` field. The fee is `commission_total`.
fn coinbase_verdict(answer: &Answer) -> Verdict {
    let mut codes = status_codes(answer);
    let body = match serde_json::from_str::<Value>(&answer.body) {
        Ok(body) => body,
        Err(_) => {
            codes.push(NOT_JSON.to_owned());
            return verdict(codes, None);
        }
    };
    if !codes.is_empty() {
        codes.extend(body.get("error").map(|e| show(Some(e))));
        return verdict(codes, None);
    }
    if !body.get("errs").is_some_and(Value::is_array) {
        codes.push("no errs list".to_owned());
        codes.extend(body.get("error").map(|e| show(Some(e))));
        return verdict(codes, None);
    }
    // A refused preview's fee is not the fee of any order, so it is not
    // stated.
    let codes = in_band_codes(&body, "errs");
    let fee = codes
        .is_empty()
        .then(|| body.get("commission_total").map(|f| show(Some(f))))
        .flatten();
    verdict(codes, fee)
}

/// One preview's printed line: what was previewed, then its verdict, or
/// the error of a call that has no answer.
fn line(
    venue: &str,
    order: &Order,
    label: &str,
    flag: &str,
    verdict: Result<Verdict, &ProbeError>,
) -> String {
    let subject = format!(
        "{venue} {} {} {} ({label}) flag {flag}",
        order.product,
        order.side.name(),
        order.size,
    );
    let verdict = match verdict {
        Ok(verdict) => verdict,
        Err(error) => return format!("{subject}: {error}"),
    };
    let outcome = match &verdict.refusal {
        None => "accepted".to_owned(),
        Some(codes) => format!("refused: {}", codes.join("; ")),
    };
    let fee = match &verdict.fee {
        Some(fee) => format!("{fee}, token not stated"),
        None => "not stated".to_owned(),
    };
    format!("{subject}: {outcome}; fee {fee}")
}

/// Each side's four sizes, with the side's price; a line for each size
/// that cannot be previewed.
fn plan<'a>(
    venue: &str,
    product: &'a str,
    listing: &Listing,
    skipped: &mut Vec<String>,
) -> Vec<(Order<'a>, &'static str)> {
    let mut orders = Vec::new();
    for side in [Side::Buy, Side::Sell] {
        let Some(price) = side.price(listing) else {
            skipped.push(format!("{venue} {product} {}: no price", side.name()));
            continue;
        };
        for (label, size) in sizes(listing, price) {
            match size {
                Some(size) => orders.push((
                    Order {
                        product,
                        side,
                        size,
                        price,
                    },
                    label,
                )),
                None => skipped.push(format!(
                    "{venue} {product} {} ({label}): no size above zero within range",
                    side.name()
                )),
            }
        }
    }
    orders
}

async fn probe_kraken(client: &Client, credentials: &KrakenCredentials, pair: &str) {
    let pairs = public_read(
        client,
        format!("{KRAKEN_BASE}/0/public/AssetPairs?pair={pair}"),
    )
    .await;
    let ticker = public_read(client, format!("{KRAKEN_BASE}/0/public/Ticker?pair={pair}")).await;
    let listing = pairs.and_then(|pairs| kraken_listing(&pairs, &ticker?));
    let listing = match listing {
        Ok(listing) => listing,
        Err(error) => return println!("kraken {pair}: cannot read the listing: {error}"),
    };
    let mut skipped = Vec::new();
    let orders = plan("kraken", pair, &listing, &mut skipped);
    skipped.iter().for_each(|line| println!("{line}"));
    let mut nonces = Nonces::default();
    for (order, label) in orders {
        for flag in KRAKEN_FEE_FLAGS {
            tokio::time::sleep(Duration::from_millis(KRAKEN_PAUSE_MILLIS)).await;
            let fields = kraken_order_fields(&order, flag);
            let outcome = match kraken_order_request(client, credentials, fields, nonces.take()) {
                Ok(request) => send(client, request).await,
                Err(error) => Err(error),
            };
            let verdict = outcome.as_ref().map(kraken_verdict);
            println!("{}", line("kraken", &order, label, flag, verdict));
        }
    }
}

async fn probe_coinbase(client: &Client, credentials: &CoinbaseCredentials, product: &str) {
    let url = format!("https://{COINBASE_HOST}{COINBASE_PRODUCT_PATH}/{product}");
    let listing = match public_read(client, url)
        .await
        .and_then(|p| coinbase_listing(&p))
    {
        Ok(listing) => listing,
        Err(error) => return println!("coinbase {product}: cannot read the listing: {error}"),
    };
    let mut skipped = Vec::new();
    let orders = plan("coinbase", product, &listing, &mut skipped);
    skipped.iter().for_each(|line| println!("{line}"));
    for (order, label) in orders {
        let outcome = match coinbase_preview_request(client, credentials, &order, now()) {
            Ok(request) => send(client, request).await,
            Err(error) => Err(error),
        };
        let verdict = outcome.as_ref().map(coinbase_verdict);
        println!("{}", line("coinbase", &order, label, "none", verdict));
    }
}

/// The command line, once read.
#[derive(Debug, Default, PartialEq, Eq)]
struct Args {
    kraken_key: Option<PathBuf>,
    coinbase_key: Option<PathBuf>,
    pairs: Vec<String>,
    products: Vec<String>,
}

#[derive(Debug, PartialEq, Eq)]
enum Command {
    Help,
    Probe(Args),
}

const HELP: &str = "\
usage: order_probe [--kraken-key <path>] [--kraken-pair <pair>]...
                   [--coinbase-key <path>] [--coinbase-product <product>]...

Previews a buy and a sell of each product at its smallest size, just under
it, at its smallest value and just under it, and places no order: Kraken's
AddOrder with validate set (each twice, flag fcib then fciq), Coinbase's
order preview. Limit orders, post-only, priced 5% away from the last trade.
A Kraken pair is its id or altname (XBTUSD), a Coinbase product its id
(BTC-USD). A venue's key is named when, and only when, it has a product.

Each key file holds two lines: the key id, then the secret. Kraken's
validate call needs a key allowed to place orders, which the node's own key
is not: make a key for this probe alone, and delete the key and its file
once the run is done. Coinbase's preview needs only the view permission, so
its file may hold the node's own key. The probe never prints a key, a
signature, a header or a raw answer.";

/// A product name: letters, digits and `-`, so it sits in a URL as one
/// path segment or query value. Kraken's `AddOrder` takes a pair's id or
/// altname, neither of which holds a `/`.
fn product_name(name: &str) -> bool {
    !name.is_empty() && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
}

/// Each key is named exactly when its venue has a product to preview.
fn command(args: &[String]) -> Option<Command> {
    if let [flag] = args {
        return (flag == "--help").then_some(Command::Help);
    }
    if !args.len().is_multiple_of(2) {
        return None;
    }
    let mut parsed = Args::default();
    for option in args.chunks(2) {
        let value = option[1].clone();
        let key = match option[0].as_str() {
            "--kraken-key" => &mut parsed.kraken_key,
            "--coinbase-key" => &mut parsed.coinbase_key,
            "--kraken-pair" if product_name(&value) => {
                parsed.pairs.push(value);
                continue;
            }
            "--coinbase-product" if product_name(&value) => {
                parsed.products.push(value);
                continue;
            }
            _ => return None,
        };
        if key.replace(value.into()).is_some() {
            return None;
        }
    }
    let kraken = parsed.kraken_key.is_some() == !parsed.pairs.is_empty();
    let coinbase = parsed.coinbase_key.is_some() == !parsed.products.is_empty();
    let any = !parsed.pairs.is_empty() || !parsed.products.is_empty();
    (kraken && coinbase && any).then_some(Command::Probe(parsed))
}

fn load<T>(
    path: Option<&PathBuf>,
    parse: fn(&str) -> Result<T, String>,
) -> Result<Option<T>, String> {
    let Some(path) = path else {
        return Ok(None);
    };
    let text = read_key_file(path).map_err(|e| format!("cannot read a key file: {e}"))?;
    parse(&text)
        .map(Some)
        .map_err(|e| format!("a key file: {e}"))
}

async fn probe(
    args: &Args,
    kraken: Option<&KrakenCredentials>,
    coinbase: Option<&CoinbaseCredentials>,
) {
    let client = Client::builder()
        .https_only(true)
        .no_proxy()
        .timeout(Duration::from_secs(CALL_TIMEOUT_SECS))
        .build();
    let client = match client {
        Ok(client) => client,
        Err(error) => return eprintln!("cannot build the HTTP client: {}", error.without_url()),
    };
    if let Some(credentials) = kraken {
        for pair in &args.pairs {
            probe_kraken(&client, credentials, pair).await;
        }
    }
    if let Some(credentials) = coinbase {
        for product in &args.products {
            probe_coinbase(&client, credentials, product).await;
        }
    }
}

fn run(args: &Args) -> Result<(), String> {
    let kraken = load(args.kraken_key.as_ref(), kraken_keys)?;
    let coinbase = load(args.coinbase_key.as_ref(), coinbase_keys)?;
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|e| format!("cannot start the runtime: {e}"))?;
    runtime.block_on(probe(args, kraken.as_ref(), coinbase.as_ref()));
    Ok(())
}

fn main() -> ExitCode {
    // An argument that is not UTF-8 gets the usage, not a panic.
    let args: Option<Vec<String>> = std::env::args_os()
        .skip(1)
        .map(|arg| arg.into_string().ok())
        .collect();
    match args.as_deref().and_then(command) {
        Some(Command::Help) => {
            println!("{HELP}");
            ExitCode::SUCCESS
        }
        Some(Command::Probe(args)) => match run(&args) {
            Ok(()) => ExitCode::SUCCESS,
            Err(error) => {
                eprintln!("{error}");
                ExitCode::FAILURE
            }
        },
        None => {
            eprintln!("{HELP}");
            ExitCode::from(2)
        }
    }
}

#[cfg(test)]
mod tests {
    use base64::engine::general_purpose::URL_SAFE_NO_PAD;
    use ed25519_dalek::SigningKey;

    use super::*;

    fn dec(text: &str) -> Dec {
        Dec::parse(text).expect("a decimal")
    }

    fn kraken() -> KrakenCredentials {
        kraken_keys(&format!(
            "kraken-id\n{}\n",
            STANDARD.encode(b"kraken secret")
        ))
        .expect("valid")
    }

    fn coinbase() -> CoinbaseCredentials {
        let pair = SigningKey::from_bytes(&rand::random::<[u8; 32]>()).to_keypair_bytes();
        coinbase_keys(&format!("coinbase-id\n{}", STANDARD.encode(pair))).expect("valid")
    }

    fn body(request: &Request) -> Value {
        let bytes = request.body().and_then(|b| b.as_bytes()).expect("a body");
        serde_json::from_slice(bytes).expect("a JSON body")
    }

    /// Kraken's `AssetPairs` and `Ticker` reference answers, trimmed.
    fn kraken_reference() -> (Value, Value) {
        let pairs = json!({"error": [], "result": {"XXBTZUSD": {
            "altname": "XBTUSD", "lot_decimals": 8, "pair_decimals": 1,
            "ordermin": "0.0001", "costmin": "0.5", "tick_size": "0.1",
        }}});
        let ticker = json!({"error": [], "result": {"XXBTZUSD": {
            "c": ["30300.10000", "0.00067643"],
        }}});
        (pairs, ticker)
    }

    /// Coinbase's public product reference answer, trimmed.
    fn coinbase_reference() -> Value {
        json!({
            "product_id": "BTC-USD", "price": "140.21",
            "base_increment": "0.00000001", "quote_increment": "0.01",
            "price_increment": "0.01", "base_min_size": "0.00000002",
            "quote_min_size": "1", "limit_only": false,
        })
    }

    fn order(side: Side) -> Order<'static> {
        Order {
            product: "XBTUSD",
            side,
            size: dec("0.0001"),
            price: dec("28785.1"),
        }
    }

    #[test]
    fn decimals_parse_round_and_print_without_floats() {
        assert_eq!(dec("0.00010").to_string(), "0.0001");
        assert_eq!(dec("30300.10000").to_string(), "30300.1");
        assert_eq!(dec("5").to_string(), "5");
        for bad in ["", ".", "-1", "1e5", "1.2.3", "0.1234567890123456789"] {
            assert_eq!(Dec::parse(bad), None, "{bad}");
        }
        assert_eq!(
            dec("0.0001").minus(dec("0.00000001")),
            Some(dec("0.00009999"))
        );
        assert_eq!(dec("0.0001").minus(dec("0.0001")), None);
        let last = dec("30300.1");
        let down = last.percent(95).and_then(|p| p.round_to(dec("0.1"), false));
        let up = last.percent(105).and_then(|p| p.round_to(dec("0.1"), true));
        assert_eq!(down.map(|p| p.to_string()).as_deref(), Some("28785"));
        assert_eq!(up.map(|p| p.to_string()).as_deref(), Some("31815.2"));
    }

    #[test]
    fn the_listings_read_from_the_reference_answers() {
        let (pairs, ticker) = kraken_reference();
        let listing = kraken_listing(&pairs, &ticker).expect("reads");
        assert_eq!(
            listing,
            Listing {
                min_size: dec("0.0001"),
                min_value: dec("0.5"),
                size_step: dec("0.00000001"),
                price_step: dec("0.1"),
                last: dec("30300.10000"),
            }
        );
        let refused = json!({"error": ["EQuery:Unknown asset pair"]});
        assert_eq!(
            kraken_listing(&refused, &ticker),
            Err("EQuery:Unknown asset pair".to_owned())
        );
        assert_eq!(
            coinbase_listing(&coinbase_reference()),
            Ok(Listing {
                min_size: dec("0.00000002"),
                min_value: dec("1"),
                size_step: dec("0.00000001"),
                price_step: dec("0.01"),
                last: dec("140.21"),
            })
        );
        let mut missing = coinbase_reference();
        missing["quote_min_size"] = json!(1);
        assert_eq!(
            coinbase_listing(&missing),
            Err("quote_min_size is absent or not a decimal".to_owned())
        );
    }

    #[test]
    fn each_side_previews_the_four_sizes() {
        let (pairs, ticker) = kraken_reference();
        let listing = kraken_listing(&pairs, &ticker).expect("reads");
        let buy = Side::Buy.price(&listing).expect("a price");
        let sell = Side::Sell.price(&listing).expect("a price");
        assert_eq!(
            (buy.to_string(), sell.to_string()),
            ("28785".into(), "31815.2".into())
        );
        let shown = |price| sizes(&listing, price).map(|(l, s)| (l, s.map(|s| s.to_string())));
        // 0.5 / 28785 = 0.0000173701... rounded up to the lot step.
        assert_eq!(
            shown(buy),
            [
                ("smallest size", Some("0.0001".to_owned())),
                ("under smallest size", Some("0.00009999".to_owned())),
                ("smallest value", Some("0.00001738".to_owned())),
                ("under smallest value", Some("0.00001737".to_owned())),
            ]
        );
        // 0.5 / 31815.2 = 0.0000157157...
        assert_eq!(
            shown(sell),
            [
                ("smallest size", Some("0.0001".to_owned())),
                ("under smallest size", Some("0.00009999".to_owned())),
                ("smallest value", Some("0.00001572".to_owned())),
                ("under smallest value", Some("0.00001571".to_owned())),
            ]
        );
        let free = Listing {
            min_value: dec("0"),
            ..kraken_listing(&pairs, &ticker).expect("reads")
        };
        assert_eq!(
            sizes(&free, buy)[2].1,
            None,
            "a zero smallest value is skipped"
        );
        let tight = Listing {
            min_size: dec("0.00000001"),
            ..kraken_listing(&pairs, &ticker).expect("reads")
        };
        assert_eq!(sizes(&tight, buy)[1].1, None, "nothing under one step");
    }

    #[test]
    fn the_kraken_guard_refuses_a_body_without_validate() {
        let client = Client::new();
        let credentials = kraken();
        let mut fields = kraken_order_fields(&order(Side::Buy), "fcib");
        for flag in [
            None,
            Some(json!(false)),
            Some(json!("true")),
            Some(json!(1)),
        ] {
            match flag {
                None => fields.remove("validate"),
                Some(flag) => fields.insert("validate".to_owned(), flag),
            };
            let refused = kraken_order_request(&client, &credentials, fields.clone(), 7);
            assert!(matches!(refused, Err(ProbeError::NotValidate)));
        }
    }

    #[test]
    fn kraken_orders_validate_with_both_flags_and_both_sides() {
        let client = Client::new();
        let credentials = kraken();
        for (side, name) in [(Side::Buy, "buy"), (Side::Sell, "sell")] {
            for flag in KRAKEN_FEE_FLAGS {
                let fields = kraken_order_fields(&order(side), flag);
                let request =
                    kraken_order_request(&client, &credentials, fields, 9).expect("builds");
                assert_eq!(
                    request.url().as_str(),
                    "https://api.kraken.com/0/private/AddOrder"
                );
                assert_eq!(
                    body(&request),
                    json!({
                        "nonce": 9, "ordertype": "limit", "type": name,
                        "volume": "0.0001", "pair": "XBTUSD", "price": "28785.1",
                        "oflags": format!("post,{flag}"), "validate": true,
                    })
                );
                let sent =
                    std::str::from_utf8(request.body().and_then(|b| b.as_bytes()).expect("a body"))
                        .expect("UTF-8");
                let auth = credentials.sign(KRAKEN_ORDER_PATH, 9, sent).expect("signs");
                assert_eq!(request.headers()["api-sign"], auth.api_sign);
            }
        }
    }

    #[test]
    fn coinbase_previews_a_post_only_limit_sized_in_base() {
        let client = Client::new();
        assert_eq!(coinbase_preview_body(&order(Side::Buy))["side"], "BUY");
        let request = coinbase_preview_request(
            &client,
            &coinbase(),
            &order(Side::Sell),
            UnixSecs(1_765_000_000),
        )
        .expect("builds");
        assert_eq!(
            request.url().as_str(),
            "https://api.coinbase.com/api/v3/brokerage/orders/preview"
        );
        assert_eq!(
            body(&request),
            json!({
                "order_configuration": {"limit_limit_gtc": {
                    "base_size": "0.0001", "limit_price": "28785.1", "post_only": true,
                }},
                "product_id": "XBTUSD", "side": "SELL",
            })
        );
        let token = request.headers()["authorization"].to_str().expect("ASCII");
        let claims = token.split('.').nth(1).expect("a claims segment");
        let claims: Value =
            serde_json::from_slice(&URL_SAFE_NO_PAD.decode(claims).expect("base64url"))
                .expect("JSON claims");
        assert_eq!(
            claims["uri"],
            "POST api.coinbase.com/api/v3/brokerage/orders/preview"
        );
    }

    fn answer(status: u16, body: &Value) -> Answer {
        Answer {
            status: StatusCode::from_u16(status).expect("a status"),
            body: body.to_string(),
        }
    }

    #[test]
    fn the_replies_read_to_a_verdict_and_print_only_its_fields() {
        let accepted = json!({"error": [], "result": {"descr": {"order": "buy 0.0001 XBTUSD @ limit 28785.1"}}});
        let verdict = kraken_verdict(&answer(200, &accepted));
        assert_eq!(
            verdict,
            Verdict {
                refusal: None,
                fee: None,
            }
        );
        let buy = order(Side::Buy);
        assert_eq!(
            line("kraken", &buy, "smallest size", "fcib", Ok(verdict)),
            "kraken XBTUSD buy 0.0001 (smallest size) flag fcib: accepted; fee not stated"
        );
        let refused = json!({"error": ["EOrder:Order minimum not met"]});
        let verdict = kraken_verdict(&answer(200, &refused));
        assert_eq!(
            line("kraken", &buy, "under smallest size", "fciq", Ok(verdict)),
            "kraken XBTUSD buy 0.0001 (under smallest size) flag fciq: \
             refused: EOrder:Order minimum not met; fee not stated"
        );
        assert_eq!(
            line(
                "kraken",
                &buy,
                "smallest size",
                "fcib",
                Err(&ProbeError::NotValidate)
            ),
            "kraken XBTUSD buy 0.0001 (smallest size) flag fcib: \
             refused by the probe: no validate flag"
        );
        let null = json!({"error": [], "result": null});
        assert_eq!(
            kraken_verdict(&answer(200, &null)).refusal,
            Some(vec!["no result".to_owned()])
        );
        assert_eq!(
            kraken_verdict(&answer(502, &json!("gateway"))).refusal,
            Some(vec!["HTTP 502".to_owned(), "no result".to_owned()])
        );
        let not_json = Answer {
            status: StatusCode::OK,
            body: "<html>".to_owned(),
        };
        for verdict in [kraken_verdict(&not_json), coinbase_verdict(&not_json)] {
            assert_eq!(verdict.refusal, Some(vec![NOT_JSON.to_owned()]));
        }

        let previewed = json!({
            "order_total": "2.89", "commission_total": "0.0173\u{1b}", "errs": [],
            "warning": [], "preview_id": "b40bbff9-17ce-4726-8b64-9de7ae57ad26",
        });
        let verdict = coinbase_verdict(&answer(200, &previewed));
        let printed = line(
            "coinbase",
            &order(Side::Sell),
            "smallest value",
            "none",
            Ok(verdict),
        );
        assert_eq!(
            printed,
            "coinbase XBTUSD sell 0.0001 (smallest value) flag none: accepted; fee 0.0173?, token not stated"
        );
        assert!(
            !printed.contains("b40bbff9"),
            "no other reply field is printed"
        );
        let too_small =
            json!({"errs": ["PREVIEW_INVALID_QUOTE_SIZE_TOO_SMALL"], "commission_total": "0"});
        assert_eq!(
            coinbase_verdict(&answer(200, &too_small)),
            Verdict {
                refusal: Some(vec!["PREVIEW_INVALID_QUOTE_SIZE_TOO_SMALL".to_owned()]),
                fee: None,
            },
            "a refused preview states no fee"
        );
        for (not_preview, codes) in [
            (json!({}), vec!["no errs list"]),
            (
                json!({"error": "UNKNOWN", "errs": null}),
                vec!["no errs list", "UNKNOWN"],
            ),
        ] {
            assert_eq!(
                coinbase_verdict(&answer(200, &not_preview)).refusal,
                Some(codes.into_iter().map(String::from).collect())
            );
        }
        let bad = json!({"error": "INVALID_ARGUMENT", "message": "free text, never printed"});
        let verdict = coinbase_verdict(&answer(400, &bad));
        assert_eq!(
            verdict.refusal,
            Some(vec!["HTTP 400".to_owned(), "INVALID_ARGUMENT".to_owned()])
        );
    }

    #[test]
    fn a_key_file_is_two_lines_and_its_errors_carry_no_text() {
        let secret = STANDARD.encode(b"kraken secret");
        assert!(kraken_keys(&format!("id\n{secret}\n\n")).is_ok());
        for text in [
            "",
            "\nZ2hvc3Q=",
            "ghost-id",
            "ghost-id\nZ2hvc3Q=\nghost-more",
            "ghost id\nZ2hvc3Q=",
            "ghost-id\nghost*secret",
        ] {
            let error = kraken_keys(text).expect_err("refused");
            assert!(
                !error.contains("ghost") && !error.contains("Z2hvc3Q"),
                "{error}"
            );
        }
        assert!(
            coinbase_keys(&format!("id\n{secret}")).is_err(),
            "64 bytes needed"
        );
    }

    #[test]
    fn the_command_line_names_a_key_exactly_for_a_venue_in_use() {
        let parse = |line: &str| command(&line.split(' ').map(String::from).collect::<Vec<_>>());
        assert_eq!(parse("--help"), Some(Command::Help));
        assert_eq!(
            parse("--kraken-key k --kraken-pair XBTUSD --kraken-pair XXBTZUSD"),
            Some(Command::Probe(Args {
                kraken_key: Some("k".into()),
                pairs: vec!["XBTUSD".into(), "XXBTZUSD".into()],
                ..Args::default()
            }))
        );
        assert!(parse(
            "--coinbase-key c --coinbase-product BTC-USD --kraken-key k --kraken-pair XBTUSD"
        )
        .is_some());
        for bad in [
            "--kraken-key k --kraken-pair XBT/USD",
            "--coinbase-key c --coinbase-product BTC-USD/candles",
            "--kraken-key k",
            "--kraken-pair XBTUSD",
            "--kraken-key k --kraken-pair XBTUSD --coinbase-key c",
            "--kraken-key k --kraken-key k --kraken-pair XBTUSD",
            "--kraken-key k --kraken-pair XBT&USD",
            "--coinbase-product BTC-USD",
            "--kraken-key",
            "--key-file k",
        ] {
            assert_eq!(parse(bad), None, "{bad}");
        }
    }
}
