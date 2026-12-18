// cspell:word ETHUSD
// cspell:word minfee
// cspell:word nextvolume
// cspell:word tiervolume
// cspell:word XXBTZUSD
// cspell:word ZUSD

//! The fee probe: a temporary program for the attended check, which
//! confirms against the real exchanges what the fee design assumes. It makes
//! five signed requests and prints only their fee and permission fields.
//! It is not a command of the node and nothing in the node calls it
//! (`docs/node/settings.md`, "The fee probe").
//!
//! It signs with the node's own signer, `src/secrets/sign.rs`, compiled in by
//! path. The two credential types below copy the node's, so that file is
//! still the only one that unwraps a secret.
//!
//! ```text
//! cargo run -p dropset-node --example fee_probe -- --write-template <path>
//! cargo run -p dropset-node --example fee_probe -- --key-file <path> \
//!     --kraken-pair <pair> --coinbase-product <product>
//! ```

#[path = "../src/secrets/sign.rs"]
mod sign;

use std::fmt;
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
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

const KRAKEN_KEY_ID: &str = "DROPSET_NODE_KRAKEN_KEY_ID";
const KRAKEN_SECRET: &str = "DROPSET_NODE_KRAKEN_SECRET";
const COINBASE_KEY_ID: &str = "DROPSET_NODE_COINBASE_KEY_ID";
const COINBASE_SECRET: &str = "DROPSET_NODE_COINBASE_SECRET";
const NAMES: [&str; 4] = [
    KRAKEN_KEY_ID,
    KRAKEN_SECRET,
    COINBASE_KEY_ID,
    COINBASE_SECRET,
];

const KRAKEN_BASE: &str = "https://api.kraken.com";
const KRAKEN_KEY_PATH: &str = "/0/private/GetApiKeyInfo";
const KRAKEN_FEE_PATH: &str = "/0/private/TradeVolume";
const COINBASE_HOST: &str = "api.coinbase.com";
const COINBASE_KEY_PATH: &str = "/api/v3/brokerage/key_permissions";
const COINBASE_FEE_PATH: &str = "/api/v3/brokerage/transaction_summary";
const COINBASE_FEE_QUERY: &str = "product_type=SPOT";
const COINBASE_PREVIEW_PATH: &str = "/api/v3/brokerage/orders/preview";
/// The preview's size, in units of the product's quote currency.
const PREVIEW_QUOTE_SIZE: &str = "100";
const JSON: &str = "application/json";
/// How long one call may take, connecting included, before it fails.
const CALL_TIMEOUT_SECS: u64 = 30;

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

fn key_id(name: &str, value: &str) -> Result<SecretString, String> {
    if !value.is_empty() && value.bytes().all(|b| b.is_ascii_graphic()) {
        Ok(SecretString::from(value))
    } else {
        Err(format!("{name} must be printable ASCII with no spaces"))
    }
}

/// Kraken's secret: standard base64 decoding to at least one byte.
fn kraken_secret(value: &str) -> Result<SecretSlice<u8>, String> {
    match decode(value) {
        Some(bytes) if !bytes.is_empty() => Ok(SecretSlice::from(bytes.to_vec())),
        _ => Err(format!("{KRAKEN_SECRET} must be standard base64")),
    }
}

/// Coinbase's secret: standard base64 decoding to exactly 64 bytes.
fn coinbase_secret(value: &str) -> Result<SecretBox<[u8; 64]>, String> {
    SecretBox::try_init_with(|| {
        let bytes = decode(value).ok_or(())?;
        <[u8; 64]>::try_from(bytes.as_slice()).map_err(drop)
    })
    .map_err(|()| format!("{COINBASE_SECRET} must be a base64 Ed25519 key of 64 bytes"))
}

/// The two key pairs the probe signs with.
struct Keys {
    kraken: KrakenCredentials,
    coinbase: CoinbaseCredentials,
}

/// The key file's text: one `NAME=value` line per variable, blank lines and
/// `#` comments skipped. No error carries any of the file's text but a name.
fn parse_keys(text: &str) -> Result<Keys, String> {
    let mut values: [Option<&str>; 4] = [None; 4];
    for (i, line) in text.lines().enumerate() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let Some((name, value)) = line.split_once('=') else {
            return Err(format!("line {} is not NAME=value", i + 1));
        };
        let Some(slot) = NAMES.iter().position(|known| *known == name.trim()) else {
            return Err(format!("line {} names no key variable", i + 1));
        };
        if values[slot].replace(value.trim()).is_some() {
            return Err(format!("{} is set twice", NAMES[slot]));
        }
    }
    let value = |slot: usize| match values[slot] {
        Some(value) if !value.is_empty() => Ok(value),
        _ => Err(format!("{} has no value", NAMES[slot])),
    };
    Ok(Keys {
        kraken: KrakenCredentials::new(
            key_id(KRAKEN_KEY_ID, value(0)?)?,
            kraken_secret(value(1)?)?,
        ),
        coinbase: CoinbaseCredentials::new(
            key_id(COINBASE_KEY_ID, value(2)?)?,
            coinbase_secret(value(3)?)?,
        ),
    })
}

/// The template: the four names, each with an empty value.
fn template() -> String {
    NAMES.iter().map(|name| format!("{name}=\n")).collect()
}

/// Creates the template at `path`, readable and writable by its owner
/// alone. It refuses a path that already exists.
fn write_template(path: &Path) -> io::Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?;
    file.write_all(template().as_bytes())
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
        self.after(micros)
    }

    /// The nonce for a clock reading of `micros`: the reading, or one past
    /// the last nonce if the clock has not moved past it.
    fn after(&mut self, micros: u64) -> u64 {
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
}

impl fmt::Display for ProbeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ProbeError::Sign(error) => write!(f, "cannot sign: {error}"),
            ProbeError::Build(error) => write!(f, "cannot build the request: {error}"),
            ProbeError::Send(error) => write!(f, "no answer: {error}"),
        }
    }
}

impl From<SignError> for ProbeError {
    fn from(error: SignError) -> ProbeError {
        ProbeError::Sign(error)
    }
}

/// A private Kraken request: a JSON body carrying `nonce`, signed with the
/// same nonce.
fn kraken_request(
    client: &Client,
    credentials: &KrakenCredentials,
    path: &str,
    mut fields: Map<String, Value>,
    nonce: u64,
) -> Result<Request, ProbeError> {
    fields.insert("nonce".to_owned(), nonce.into());
    let body = Value::Object(fields).to_string();
    let auth = credentials.sign(path, nonce, &body)?;
    client
        .post(format!("{KRAKEN_BASE}{path}"))
        .header("API-Key", auth.api_key)
        .header("API-Sign", auth.api_sign)
        .header(CONTENT_TYPE, JSON)
        .header(ACCEPT, JSON)
        .body(body)
        .build()
        .map_err(|error| ProbeError::Build(error.without_url()))
}

fn kraken_key_request(
    client: &Client,
    credentials: &KrakenCredentials,
    nonce: u64,
) -> Result<Request, ProbeError> {
    kraken_request(client, credentials, KRAKEN_KEY_PATH, Map::new(), nonce)
}

/// `pairs`: pair names, comma-separated.
fn kraken_fee_request(
    client: &Client,
    credentials: &KrakenCredentials,
    pairs: &str,
    nonce: u64,
) -> Result<Request, ProbeError> {
    let mut fields = Map::new();
    fields.insert("pair".to_owned(), pairs.into());
    kraken_request(client, credentials, KRAKEN_FEE_PATH, fields, nonce)
}

/// A Coinbase request. The token is signed over the bare `path`; a `query`
/// is sent alongside it.
fn coinbase_request(
    client: &Client,
    credentials: &CoinbaseCredentials,
    method: Method,
    path: &str,
    query: Option<&str>,
    body: Option<Value>,
    now: UnixSecs,
) -> Result<Request, ProbeError> {
    let auth = credentials.jwt(method.as_str(), COINBASE_HOST, path, now)?;
    let url = match query {
        Some(query) => format!("https://{COINBASE_HOST}{path}?{query}"),
        None => format!("https://{COINBASE_HOST}{path}"),
    };
    let mut builder = client
        .request(method, url)
        .header(AUTHORIZATION, auth)
        .header(ACCEPT, JSON);
    if let Some(body) = body {
        builder = builder.header(CONTENT_TYPE, JSON).body(body.to_string());
    }
    builder
        .build()
        .map_err(|error| ProbeError::Build(error.without_url()))
}

fn coinbase_key_request(
    client: &Client,
    credentials: &CoinbaseCredentials,
    now: UnixSecs,
) -> Result<Request, ProbeError> {
    coinbase_request(
        client,
        credentials,
        Method::GET,
        COINBASE_KEY_PATH,
        None,
        None,
        now,
    )
}

fn coinbase_fee_request(
    client: &Client,
    credentials: &CoinbaseCredentials,
    now: UnixSecs,
) -> Result<Request, ProbeError> {
    coinbase_request(
        client,
        credentials,
        Method::GET,
        COINBASE_FEE_PATH,
        Some(COINBASE_FEE_QUERY),
        None,
        now,
    )
}

/// A market buy of [`PREVIEW_QUOTE_SIZE`] units of `product`'s quote
/// currency. A preview places nothing.
fn coinbase_preview_request(
    client: &Client,
    credentials: &CoinbaseCredentials,
    product: &str,
    now: UnixSecs,
) -> Result<Request, ProbeError> {
    let body = json!({
        "order_configuration": {"market_market_ioc": {"quote_size": PREVIEW_QUOTE_SIZE}},
        "product_id": product,
        "side": "BUY",
    });
    coinbase_request(
        client,
        credentials,
        Method::POST,
        COINBASE_PREVIEW_PATH,
        None,
        Some(body),
        now,
    )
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

/// Kraken's key read (`GetApiKeyInfo`); needs no permission.
pub async fn kraken_key_read(
    client: &Client,
    credentials: &KrakenCredentials,
    nonces: &mut Nonces,
) -> Result<Answer, ProbeError> {
    send(
        client,
        kraken_key_request(client, credentials, nonces.take())?,
    )
    .await
}

/// Kraken's fee read (`TradeVolume`); needs `Funds permissions - Query`.
pub async fn kraken_fee_read(
    client: &Client,
    credentials: &KrakenCredentials,
    nonces: &mut Nonces,
    pairs: &str,
) -> Result<Answer, ProbeError> {
    let request = kraken_fee_request(client, credentials, pairs, nonces.take())?;
    send(client, request).await
}

/// Coinbase's key read (`key_permissions`).
pub async fn coinbase_key_read(
    client: &Client,
    credentials: &CoinbaseCredentials,
    now: UnixSecs,
) -> Result<Answer, ProbeError> {
    send(client, coinbase_key_request(client, credentials, now)?).await
}

/// Coinbase's fee read (`transaction_summary`, spot).
pub async fn coinbase_fee_read(
    client: &Client,
    credentials: &CoinbaseCredentials,
    now: UnixSecs,
) -> Result<Answer, ProbeError> {
    send(client, coinbase_fee_request(client, credentials, now)?).await
}

/// Coinbase's order preview; needs the `view` permission.
pub async fn coinbase_order_preview(
    client: &Client,
    credentials: &CoinbaseCredentials,
    product: &str,
    now: UnixSecs,
) -> Result<Answer, ProbeError> {
    send(
        client,
        coinbase_preview_request(client, credentials, product, now)?,
    )
    .await
}

#[derive(Clone, Copy)]
enum Exchange {
    Kraken,
    Coinbase,
}

/// A string field as its raw text, each control character replaced by `?`
/// so an answer cannot drive the terminal; a boolean as `true` or `false`.
fn show(value: Option<&Value>) -> String {
    match value {
        None => "absent".to_owned(),
        Some(Value::String(text)) => text
            .chars()
            .map(|c| if c.is_control() { '?' } else { c })
            .collect(),
        Some(Value::Bool(flag)) => flag.to_string(),
        Some(_) => "not a string".to_owned(),
    }
}

/// The error list an answer can carry even on HTTP 200: Kraken's `error`,
/// and a Coinbase preview's `errs`.
fn in_band_errors(exchange: Exchange, body: &Value) -> Vec<String> {
    let key = match exchange {
        Exchange::Kraken => "error",
        Exchange::Coinbase => "errs",
    };
    body.get(key)
        .and_then(Value::as_array)
        .map(|errors| errors.iter().map(|e| show(Some(e))).collect())
        .unwrap_or_default()
}

/// The error text of a failed answer: Kraken's `error` list; Coinbase's
/// `error`, `message` and `errs`.
fn error_text(exchange: Exchange, body: Option<&Value>) -> String {
    let Some(body) = body else {
        return "the body is not JSON".to_owned();
    };
    let mut parts: Vec<String> = match exchange {
        Exchange::Kraken => Vec::new(),
        Exchange::Coinbase => ["error", "message"]
            .iter()
            .filter_map(|key| body.get(key))
            .map(|e| show(Some(e)))
            .collect(),
    };
    parts.extend(in_band_errors(exchange, body));
    if parts.is_empty() {
        "no error text".to_owned()
    } else {
        parts.join("; ")
    }
}

/// One call's printed lines: its picked fields, or for a failed call its
/// HTTP status and error text. A non-empty in-band error list fails a call
/// even on HTTP 200.
fn report(
    name: &str,
    exchange: Exchange,
    outcome: &Result<Answer, ProbeError>,
    pick: fn(&Value) -> Vec<String>,
) -> Vec<String> {
    let answer = match outcome {
        Ok(answer) => answer,
        Err(error) => return vec![format!("{name}: failed: {error}")],
    };
    let body: Option<Value> = serde_json::from_str(&answer.body).ok();
    let in_band = body
        .as_ref()
        .is_some_and(|body| !in_band_errors(exchange, body).is_empty());
    match &body {
        Some(body) if answer.status.is_success() && !in_band => pick(body)
            .into_iter()
            .map(|line| format!("{name}: {line}"))
            .collect(),
        _ => vec![format!(
            "{name}: failed: HTTP {}: {}",
            answer.status.as_u16(),
            error_text(exchange, body.as_ref())
        )],
    }
}

fn kraken_key_fields(body: &Value) -> Vec<String> {
    let permissions = match body.pointer("/result/permissions") {
        Some(Value::Array(items)) => items
            .iter()
            .map(|p| show(Some(p)))
            .collect::<Vec<_>>()
            .join(", "),
        other => show(other),
    };
    vec![format!("permissions: {permissions}")]
}

/// Each pair's `fee` under `fees` and `fees_maker`, keyed by Kraken's own
/// pair name.
fn kraken_fee_fields(body: &Value) -> Vec<String> {
    let mut lines = Vec::new();
    for map in ["fees", "fees_maker"] {
        match body
            .get("result")
            .and_then(|r| r.get(map))
            .and_then(Value::as_object)
        {
            Some(pairs) if !pairs.is_empty() => {
                for (pair, entry) in pairs {
                    lines.push(format!("{map}[{pair}].fee: {}", show(entry.get("fee"))));
                }
            }
            _ => lines.push(format!("{map}: absent")),
        }
    }
    lines
}

fn coinbase_key_fields(body: &Value) -> Vec<String> {
    ["can_view", "can_trade", "can_transfer"]
        .iter()
        .map(|key| format!("{key}: {}", show(body.get(key))))
        .collect()
}

fn coinbase_fee_fields(body: &Value) -> Vec<String> {
    let tier = body.get("fee_tier");
    ["pricing_tier", "taker_fee_rate", "maker_fee_rate"]
        .iter()
        .map(|key| format!("{key}: {}", show(tier.and_then(|t| t.get(key)))))
        .collect()
}

fn coinbase_preview_fields(body: &Value) -> Vec<String> {
    ["commission_total", "order_total"]
        .iter()
        .map(|key| format!("{key}: {}", show(body.get(key))))
        .collect()
}

/// Makes the five calls in order and returns the printed lines.
async fn probe(keys: &Keys, pair: &str, product: &str) -> Vec<String> {
    let client = Client::builder()
        .https_only(true)
        .no_proxy()
        .timeout(Duration::from_secs(CALL_TIMEOUT_SECS));
    let client = match client.build() {
        Ok(client) => client,
        Err(error) => {
            return vec![format!(
                "cannot build the HTTP client: {}",
                error.without_url()
            )]
        }
    };
    let mut nonces = Nonces::default();
    let mut lines = Vec::new();
    let outcome = kraken_key_read(&client, &keys.kraken, &mut nonces).await;
    lines.extend(report(
        "kraken key",
        Exchange::Kraken,
        &outcome,
        kraken_key_fields,
    ));
    let outcome = kraken_fee_read(&client, &keys.kraken, &mut nonces, pair).await;
    lines.extend(report(
        "kraken fee",
        Exchange::Kraken,
        &outcome,
        kraken_fee_fields,
    ));
    let outcome = coinbase_key_read(&client, &keys.coinbase, now()).await;
    lines.extend(report(
        "coinbase key",
        Exchange::Coinbase,
        &outcome,
        coinbase_key_fields,
    ));
    let outcome = coinbase_fee_read(&client, &keys.coinbase, now()).await;
    lines.extend(report(
        "coinbase fee",
        Exchange::Coinbase,
        &outcome,
        coinbase_fee_fields,
    ));
    let outcome = coinbase_order_preview(&client, &keys.coinbase, product, now()).await;
    lines.extend(report(
        "coinbase preview",
        Exchange::Coinbase,
        &outcome,
        coinbase_preview_fields,
    ));
    lines
}

#[derive(Debug, PartialEq, Eq)]
enum Command {
    Template(PathBuf),
    Probe {
        key_file: PathBuf,
        pair: String,
        product: String,
    },
}

const USAGE: &str = "usage: fee_probe --write-template <path>\n       \
     fee_probe --key-file <path> --kraken-pair <pair> --coinbase-product <product>";

fn command(args: &[String]) -> Option<Command> {
    match args {
        [flag, path] if flag == "--write-template" => Some(Command::Template(path.into())),
        [..] if args.len() == 6 => {
            let (mut key_file, mut pair, mut product) = (None, None, None);
            for option in args.chunks(2) {
                let slot = match option[0].as_str() {
                    "--key-file" => &mut key_file,
                    "--kraken-pair" => &mut pair,
                    "--coinbase-product" => &mut product,
                    _ => return None,
                };
                if slot.replace(option[1].clone()).is_some() {
                    return None;
                }
            }
            Some(Command::Probe {
                key_file: key_file?.into(),
                pair: pair?,
                product: product?,
            })
        }
        _ => None,
    }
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

fn run_probe(key_file: &Path, pair: &str, product: &str) -> ExitCode {
    let text = match read_key_file(key_file) {
        Ok(text) => text,
        Err(error) => {
            eprintln!("cannot read the key file: {error}");
            return ExitCode::FAILURE;
        }
    };
    let keys = match parse_keys(&text) {
        Ok(keys) => keys,
        Err(error) => {
            eprintln!("the key file: {error}");
            return ExitCode::FAILURE;
        }
    };
    let runtime = match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    {
        Ok(runtime) => runtime,
        Err(error) => {
            eprintln!("cannot start the runtime: {error}");
            return ExitCode::FAILURE;
        }
    };
    for line in runtime.block_on(probe(&keys, pair, product)) {
        println!("{line}");
    }
    ExitCode::SUCCESS
}

fn main() -> ExitCode {
    // An argument that is not UTF-8 gets the usage line, not a panic.
    let args: Option<Vec<String>> = std::env::args_os()
        .skip(1)
        .map(|arg| arg.into_string().ok())
        .collect();
    match args.as_deref().and_then(command) {
        Some(Command::Template(path)) => match write_template(&path) {
            Ok(()) => ExitCode::SUCCESS,
            Err(error) => {
                eprintln!("cannot create the template: {error}");
                ExitCode::FAILURE
            }
        },
        Some(Command::Probe {
            key_file,
            pair,
            product,
        }) => run_probe(&key_file, &pair, &product),
        None => {
            eprintln!("{USAGE}");
            ExitCode::from(2)
        }
    }
}

#[cfg(test)]
mod tests {
    use std::os::unix::fs::PermissionsExt;

    use base64::engine::general_purpose::URL_SAFE_NO_PAD;
    use ed25519_dalek::SigningKey;

    use super::*;

    const KRAKEN_ID: &str = "kraken-key-id";
    const COINBASE_ID: &str = "3f9c2b71-0d4e-4a8b-9c1f-6e2d7a5b8c90";

    fn kraken() -> KrakenCredentials {
        let secret = kraken_secret(&STANDARD.encode(b"kraken secret")).expect("valid");
        KrakenCredentials::new(SecretString::from(KRAKEN_ID), secret)
    }

    fn coinbase_pair() -> [u8; 64] {
        SigningKey::from_bytes(&rand::random::<[u8; 32]>()).to_keypair_bytes()
    }

    fn coinbase() -> CoinbaseCredentials {
        let secret = SecretBox::new(Box::new(coinbase_pair()));
        CoinbaseCredentials::new(SecretString::from(COINBASE_ID), secret)
    }

    fn body(request: &Request) -> Value {
        let bytes = request.body().and_then(|b| b.as_bytes()).expect("a body");
        serde_json::from_slice(bytes).expect("a JSON body")
    }

    fn header<'a>(request: &'a Request, name: &str) -> &'a str {
        request
            .headers()
            .get(name)
            .unwrap_or_else(|| panic!("{name} is present"))
            .to_str()
            .expect("ASCII")
    }

    /// The `uri` claim of a request's Coinbase token.
    fn token_uri(request: &Request) -> Value {
        let token = header(request, "authorization")
            .strip_prefix("Bearer ")
            .expect("a bearer token");
        let claims = token.split('.').nth(1).expect("a claims segment");
        let claims: Value =
            serde_json::from_slice(&URL_SAFE_NO_PAD.decode(claims).expect("base64url"))
                .expect("JSON claims");
        claims["uri"].clone()
    }

    #[test]
    fn kraken_requests_carry_the_signed_nonce_in_their_body() {
        let client = Client::new();
        let credentials = kraken();
        let key = kraken_key_request(&client, &credentials, 7).expect("builds");
        let fee = kraken_fee_request(&client, &credentials, "XBTUSD,ETHUSD", 8).expect("builds");
        for (request, path, expected) in [
            (&key, KRAKEN_KEY_PATH, json!({"nonce": 7})),
            (
                &fee,
                KRAKEN_FEE_PATH,
                json!({"nonce": 8, "pair": "XBTUSD,ETHUSD"}),
            ),
        ] {
            assert_eq!(request.method(), Method::POST);
            assert_eq!(
                request.url().as_str(),
                format!("https://api.kraken.com{path}")
            );
            assert_eq!(body(request), expected);
            assert_eq!(header(request, "content-type"), JSON);
            assert_eq!(header(request, "accept"), JSON);
            assert_eq!(header(request, "api-key"), KRAKEN_ID);
            let sent =
                std::str::from_utf8(request.body().and_then(|b| b.as_bytes()).expect("a body"))
                    .expect("UTF-8");
            let nonce = expected["nonce"].as_u64().expect("a nonce");
            let auth = credentials.sign(path, nonce, sent).expect("signs");
            assert_eq!(request.headers()["api-sign"], auth.api_sign);
        }
    }

    #[test]
    fn coinbase_requests_sign_the_bare_path_and_send_the_query() {
        let client = Client::new();
        let credentials = coinbase();
        let now = UnixSecs(1_765_000_000);
        let key = coinbase_key_request(&client, &credentials, now).expect("builds");
        let fee = coinbase_fee_request(&client, &credentials, now).expect("builds");
        let preview =
            coinbase_preview_request(&client, &credentials, "BTC-USD", now).expect("builds");
        for (request, method, url, uri) in [
            (
                &key,
                Method::GET,
                "https://api.coinbase.com/api/v3/brokerage/key_permissions",
                "GET api.coinbase.com/api/v3/brokerage/key_permissions",
            ),
            (
                &fee,
                Method::GET,
                "https://api.coinbase.com/api/v3/brokerage/transaction_summary?product_type=SPOT",
                "GET api.coinbase.com/api/v3/brokerage/transaction_summary",
            ),
            (
                &preview,
                Method::POST,
                "https://api.coinbase.com/api/v3/brokerage/orders/preview",
                "POST api.coinbase.com/api/v3/brokerage/orders/preview",
            ),
        ] {
            assert_eq!(request.method(), method);
            assert_eq!(request.url().as_str(), url);
            assert_eq!(token_uri(request), uri);
            assert_eq!(header(request, "accept"), JSON);
        }
        assert!(key.body().is_none() && fee.body().is_none());
        assert_eq!(header(&preview, "content-type"), JSON);
        assert_eq!(
            body(&preview),
            json!({
                "order_configuration": {"market_market_ioc": {"quote_size": "100"}},
                "product_id": "BTC-USD",
                "side": "BUY",
            })
        );
    }

    #[test]
    fn nonces_follow_the_clock_and_never_repeat_or_fall() {
        let mut nonces = Nonces::default();
        assert_eq!(nonces.after(1_000), 1_000);
        assert_eq!(nonces.after(1_000), 1_001);
        assert_eq!(nonces.after(500), 1_002);
        assert_eq!(nonces.after(5_000), 5_000);
        let (a, b) = (nonces.take(), nonces.take());
        // A clock read in microseconds: past 2020 at that scale.
        assert!(1_600_000_000_000_000 < a && a < b);
    }

    #[test]
    fn the_template_names_the_four_variables_and_only_its_owner_reads_it() {
        let dir = std::env::temp_dir().join(format!("fee-probe-test-{}", std::process::id()));
        fs::create_dir_all(&dir).expect("a test directory");
        let path = dir.join("keys.env");
        let _ = fs::remove_file(&path);
        write_template(&path).expect("writes");
        let text = fs::read_to_string(&path).expect("reads");
        let mode = fs::metadata(&path).expect("metadata").permissions().mode();
        let again = write_template(&path).map_err(|e| e.kind());
        fs::remove_dir_all(&dir).expect("cleans up");
        assert_eq!(
            text,
            "DROPSET_NODE_KRAKEN_KEY_ID=\nDROPSET_NODE_KRAKEN_SECRET=\n\
             DROPSET_NODE_COINBASE_KEY_ID=\nDROPSET_NODE_COINBASE_SECRET=\n"
        );
        assert_eq!(mode & 0o777, 0o600);
        assert_eq!(again, Err(io::ErrorKind::AlreadyExists));
    }

    #[test]
    fn the_key_file_reaches_the_credentials_and_its_errors_carry_no_value() {
        let kraken_secret = STANDARD.encode(b"kraken secret");
        let coinbase_secret = STANDARD.encode(coinbase_pair());
        let text = format!(
            "# keys\n{KRAKEN_KEY_ID}={KRAKEN_ID}\n{KRAKEN_SECRET}={kraken_secret}\n\n\
             {COINBASE_KEY_ID}={COINBASE_ID}\n{COINBASE_SECRET} = {coinbase_secret}\n"
        );
        let keys = parse_keys(&text).expect("valid");
        assert!(keys.kraken.sign(KRAKEN_KEY_PATH, 1, "{}").is_ok());
        assert!(keys
            .coinbase
            .jwt("GET", COINBASE_HOST, "/x", UnixSecs(1))
            .is_ok());

        assert_eq!(
            parse_keys(&template()).err().as_deref(),
            Some("DROPSET_NODE_KRAKEN_KEY_ID has no value")
        );
        for (bad, error) in [
            ("hunter2", "line 1 is not NAME=value"),
            ("OTHER=hunter2", "line 1 names no key variable"),
            (
                &format!("{KRAKEN_KEY_ID}=a\n{KRAKEN_KEY_ID}=hunter2"),
                "DROPSET_NODE_KRAKEN_KEY_ID is set twice",
            ),
        ] {
            assert_eq!(parse_keys(bad).err().as_deref(), Some(error));
        }
        let short = text.replace(&coinbase_secret, "aHVudGVyMg==");
        let error = parse_keys(&short).err().expect("too short");
        assert_eq!(
            error,
            "DROPSET_NODE_COINBASE_SECRET must be a base64 Ed25519 key of 64 bytes"
        );
    }

    fn answer(status: u16, body: &Value) -> Result<Answer, ProbeError> {
        Ok(Answer {
            status: StatusCode::from_u16(status).expect("a status"),
            body: body.to_string(),
        })
    }

    #[test]
    fn the_printer_emits_only_the_listed_fields() {
        let kraken_key = json!({"error": [], "result": {
            "apiKey": "SECRET-KEY-ID", "nonce": "1", "permissions": ["query-funds", "query-open"],
        }});
        let kraken_fee = json!({"error": [], "result": {
            "currency": "ZUSD", "volume": "12345.6789",
            "fees": {"XXBTZUSD": {"fee": "0.2600", "minfee": "0.1000", "tiervolume": "0.0000"}},
            "fees_maker": {"XXBTZUSD": {"fee": "0.1600", "nextvolume": "50000.0000"}},
        }});
        let coinbase_key = json!({
            "can_view": true, "can_trade": false, "can_transfer": false,
            "portfolio_uuid": "SECRET-PORTFOLIO", "portfolio_type": "DEFAULT",
        });
        let coinbase_fee = json!({
            "total_volume": 999.5, "total_fees": 12.25, "total_balance": "4321.00",
            "fee_tier": {"pricing_tier": "Advanced 1", "taker_fee_rate": "0.012",
                         "maker_fee_rate": "0.006", "usd_from": "0", "usd_to": "1000"},
        });
        let preview = json!({
            "commission_total": "1.2", "order_total": "100", "quote_size": "98.8",
            "base_size": "0.001", "preview_id": "SECRET-PREVIEW",
        });
        let mut lines = Vec::new();
        lines.extend(report(
            "kraken key",
            Exchange::Kraken,
            &answer(200, &kraken_key),
            kraken_key_fields,
        ));
        lines.extend(report(
            "kraken fee",
            Exchange::Kraken,
            &answer(200, &kraken_fee),
            kraken_fee_fields,
        ));
        lines.extend(report(
            "coinbase key",
            Exchange::Coinbase,
            &answer(200, &coinbase_key),
            coinbase_key_fields,
        ));
        lines.extend(report(
            "coinbase fee",
            Exchange::Coinbase,
            &answer(200, &coinbase_fee),
            coinbase_fee_fields,
        ));
        lines.extend(report(
            "coinbase preview",
            Exchange::Coinbase,
            &answer(200, &preview),
            coinbase_preview_fields,
        ));
        assert_eq!(
            lines,
            [
                "kraken key: permissions: query-funds, query-open",
                "kraken fee: fees[XXBTZUSD].fee: 0.2600",
                "kraken fee: fees_maker[XXBTZUSD].fee: 0.1600",
                "coinbase key: can_view: true",
                "coinbase key: can_trade: false",
                "coinbase key: can_transfer: false",
                "coinbase fee: pricing_tier: Advanced 1",
                "coinbase fee: taker_fee_rate: 0.012",
                "coinbase fee: maker_fee_rate: 0.006",
                "coinbase preview: commission_total: 1.2",
                "coinbase preview: order_total: 100",
            ]
        );
    }

    #[test]
    fn a_failed_call_prints_its_status_and_error_text() {
        let kraken = json!({"error": ["EGeneral:\u{1b}[2JDenied"], "result": {"volume": "1"}});
        let coinbase =
            json!({"error": "PERMISSION_DENIED", "message": "missing view", "portfolio_uuid": "P"});
        let preview = json!({
            "commission_total": "0", "order_total": "0", "errs": ["PREVIEW_INSUFFICIENT_FUND"],
        });
        let not_json = Ok(Answer {
            status: StatusCode::BAD_GATEWAY,
            body: "<html>".to_owned(),
        });
        let sign = Err(ProbeError::Sign(SignError::Request));
        assert_eq!(
            [
                report(
                    "k",
                    Exchange::Kraken,
                    &answer(200, &kraken),
                    kraken_fee_fields
                ),
                report(
                    "c",
                    Exchange::Coinbase,
                    &answer(403, &coinbase),
                    coinbase_key_fields
                ),
                report(
                    "p",
                    Exchange::Coinbase,
                    &answer(200, &preview),
                    coinbase_preview_fields
                ),
                report("c", Exchange::Coinbase, &not_json, coinbase_key_fields),
                report("c", Exchange::Coinbase, &sign, coinbase_key_fields),
            ]
            .concat(),
            [
                "k: failed: HTTP 200: EGeneral:?[2JDenied",
                "c: failed: HTTP 403: PERMISSION_DENIED; missing view",
                "p: failed: HTTP 200: PREVIEW_INSUFFICIENT_FUND",
                "c: failed: HTTP 502: the body is not JSON",
                "c: failed: cannot sign: the request's method, host or path cannot be signed",
            ]
        );
    }

    #[test]
    fn the_command_line_takes_the_two_forms_only() {
        let args = |text: &str| text.split(' ').map(str::to_owned).collect::<Vec<_>>();
        assert_eq!(
            command(&args("--write-template t")),
            Some(Command::Template("t".into()))
        );
        assert_eq!(
            command(&args(
                "--coinbase-product BTC-USD --key-file k --kraken-pair XBTUSD"
            )),
            Some(Command::Probe {
                key_file: "k".into(),
                pair: "XBTUSD".into(),
                product: "BTC-USD".into()
            })
        );
        for bad in [
            "--key-file k",
            "--key-file k --key-file k --kraken-pair p",
            "--write-template",
        ] {
            assert_eq!(command(&args(bad)), None);
        }
    }
}
