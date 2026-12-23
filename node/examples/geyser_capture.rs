// cspell:word interslot

//! The Geyser capture: an attended tool that connects to a chain's primary
//! Geyser endpoint and prints one line per message that arrives. It shows
//! how a provider's slot statuses, block meta, account writes and
//! transactions look on the wire, and whether re-sending the request with a
//! second filter added disturbs the first. It is not a command of the node
//! and nothing in the node calls it (`docs/node/settings.md`, "The Geyser
//! capture").
//!
//! It reads `DROPSET_NODE_GEYSER_<CHAIN>` with the node's own parser and
//! connects with the node's own `geyser_connect`: `src/secrets/` is compiled
//! in by path, so `endpoint.rs` is still the only file that unwraps a
//! secret. The parser's error type comes in by path too, with the few
//! settings items it names copied below.
//!
//! ```text
//! cargo run -p dropset-node --example geyser_capture -- --accounts <a,b> \
//!     [--add-accounts <c,d> --add-after <secs>] [--duration <secs>] \
//!     [--chain <name>] [--out <path>] [--answer-pings]
//! ```

#[path = "../src/settings/error.rs"]
#[allow(dead_code, reason = "the capture reads only the Geyser errors")]
mod settings_error;

#[path = "../src/secrets/mod.rs"]
#[allow(dead_code, reason = "the capture uses only the Geyser half")]
mod secrets;

/// The settings module as the compiled-in files name it.
mod settings {
    pub use crate::settings_error::{GeyserFault, SettingsError};
}

use std::collections::BTreeMap;
use std::fs::File;
use std::io::Write;
use std::process::ExitCode;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use tokio::sync::mpsc;
use tokio_stream::wrappers::ReceiverStream;
use yellowstone_grpc_proto::geyser::subscribe_update::UpdateOneof;
use yellowstone_grpc_proto::geyser::{
    CommitmentLevel, SlotStatus, SubscribeRequest, SubscribeRequestFilterAccounts,
    SubscribeRequestFilterBlocksMeta, SubscribeRequestFilterSlots,
    SubscribeRequestFilterTransactions, SubscribeRequestPing, SubscribeUpdate,
};
use yellowstone_grpc_proto::prost::Message;

// The settings items `error.rs` names, copied from `src/settings/mod.rs`.
const ENABLE: &str = "DROPSET_NODE_ENABLE";
const DB_MODE: &str = "DROPSET_NODE_DB_MODE";
const KRAKEN_KEY_ID: &str = "DROPSET_NODE_KRAKEN_KEY_ID";
const KRAKEN_SECRET: &str = "DROPSET_NODE_KRAKEN_SECRET";
const COINBASE_KEY_ID: &str = "DROPSET_NODE_COINBASE_KEY_ID";
const COINBASE_SECRET: &str = "DROPSET_NODE_COINBASE_SECRET";

#[derive(Clone, Copy)]
enum Module {
    Ingest,
    Record,
}

impl Module {
    const ALL: [Module; 2] = [Module::Ingest, Module::Record];

    fn name(self) -> &'static str {
        match self {
            Module::Ingest => "ingest",
            Module::Record => "record",
        }
    }
}

const USAGE: &str = "usage: geyser_capture --accounts <a,b> \
[--add-accounts <c,d> --add-after <secs>] [--duration <secs>] [--chain <name>] [--out <path>] \
[--answer-pings]";

/// What the command line asks for.
struct Args {
    chain: String,
    accounts: Vec<String>,
    /// The second filter's addresses and the wait before it is added.
    add: Option<(Vec<String>, Duration)>,
    duration: Duration,
    out: Option<String>,
    /// Reply to each server ping with a ping-only request.
    answer_pings: bool,
}

fn list(value: &str) -> Vec<String> {
    value
        .split(',')
        .map(str::trim)
        .filter(|a| !a.is_empty())
        .map(str::to_owned)
        .collect()
}

fn secs(flag: &str, value: &str) -> Result<Duration, String> {
    value
        .parse()
        .map(Duration::from_secs)
        .map_err(|_| format!("{flag}: expected whole seconds, got \"{value}\""))
}

fn parse_args(mut argv: impl Iterator<Item = String>) -> Result<Args, String> {
    let (mut chain, mut accounts, mut add_accounts, mut add_after) =
        ("solana".to_owned(), Vec::new(), None, None);
    let (mut duration, mut out, mut answer_pings) = (Duration::from_secs(60), None, false);
    while let Some(flag) = argv.next() {
        if flag == "--answer-pings" {
            answer_pings = true;
            continue;
        }
        let value = argv.next().ok_or_else(|| format!("{flag} needs a value"))?;
        match flag.as_str() {
            "--chain" => chain = value,
            "--accounts" => accounts = list(&value),
            "--add-accounts" => add_accounts = Some(list(&value)),
            "--add-after" => add_after = Some(secs(&flag, &value)?),
            "--duration" => duration = secs(&flag, &value)?,
            "--out" => out = Some(value),
            _ => return Err(format!("unknown flag {flag}")),
        }
    }
    if accounts.is_empty() {
        return Err("--accounts names no address".to_owned());
    }
    let add = match (add_accounts, add_after) {
        (Some(accounts), _) if accounts.is_empty() => {
            return Err("--add-accounts names no address".to_owned())
        }
        (Some(_), Some(after)) if after >= duration => {
            return Err("--add-after must be less than --duration".to_owned())
        }
        (Some(accounts), Some(after)) => Some((accounts, after)),
        (None, None) => None,
        _ => return Err("--add-accounts and --add-after go together".to_owned()),
    };
    Ok(Args {
        chain,
        accounts,
        add,
        duration,
        out,
        answer_pings,
    })
}

/// The request: every slot status, block meta, and for each named filter
/// its accounts and the non-vote transactions that mention them, all at
/// processed commitment. A re-send carries every filter, the first among
/// them, since a request replaces the whole subscription.
fn request(filters: &[(&str, &[String])]) -> SubscribeRequest {
    let mut request = SubscribeRequest {
        commitment: Some(CommitmentLevel::Processed as i32),
        ..SubscribeRequest::default()
    };
    request.slots.insert(
        "slots".to_owned(),
        SubscribeRequestFilterSlots {
            filter_by_commitment: Some(false),
            interslot_updates: Some(true),
        },
    );
    request.blocks_meta.insert(
        "blocks_meta".to_owned(),
        SubscribeRequestFilterBlocksMeta::default(),
    );
    for (name, accounts) in filters {
        request.accounts.insert(
            (*name).to_owned(),
            SubscribeRequestFilterAccounts {
                account: accounts.to_vec(),
                ..SubscribeRequestFilterAccounts::default()
            },
        );
        request.transactions.insert(
            (*name).to_owned(),
            SubscribeRequestFilterTransactions {
                vote: Some(false),
                account_include: accounts.to_vec(),
                ..SubscribeRequestFilterTransactions::default()
            },
        );
    }
    request
}

/// One update's kind and fields: slot, status or address, write version,
/// signature and bank id, each `-` when the kind has none.
fn fields(update: &UpdateOneof) -> (&'static str, [String; 5]) {
    let dash = || "-".to_owned();
    let some = |n: Option<u64>| n.map_or_else(dash, |n| n.to_string());
    let b58 = |bytes: &[u8]| bs58::encode(bytes).into_string();
    match update {
        UpdateOneof::Slot(slot) => {
            let status = SlotStatus::try_from(slot.status)
                .map_or_else(|_| slot.status.to_string(), |s| s.as_str_name().to_owned());
            let (s, b) = (slot.slot.to_string(), some(slot.bank_id));
            ("slot", [s, status, dash(), dash(), b])
        }
        UpdateOneof::BlockMeta(meta) => {
            let (s, b) = (meta.slot.to_string(), meta.bank_id.to_string());
            ("block_meta", [s, meta.blockhash.clone(), dash(), dash(), b])
        }
        UpdateOneof::Account(write) => {
            let info = write.account.as_ref();
            let address = info.map_or_else(dash, |i| b58(&i.pubkey));
            let version = info.map_or_else(dash, |i| i.write_version.to_string());
            let signature = info
                .and_then(|i| i.txn_signature.as_deref())
                .map_or_else(dash, b58);
            let (s, b) = (write.slot.to_string(), some(write.bank_id));
            ("account", [s, address, version, signature, b])
        }
        UpdateOneof::Transaction(tx) => {
            let signature = tx
                .transaction
                .as_ref()
                .map_or_else(dash, |t| b58(&t.signature));
            let (s, b) = (tx.slot.to_string(), tx.bank_id.to_string());
            ("transaction", [s, dash(), dash(), signature, b])
        }
        UpdateOneof::Ping(_) => ("ping", [dash(), dash(), dash(), dash(), dash()]),
        UpdateOneof::Pong(_) => ("pong", [dash(), dash(), dash(), dash(), dash()]),
        _ => ("other", [dash(), dash(), dash(), dash(), dash()]),
    }
}

/// The receive time, in microseconds since the epoch.
fn now_us() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |since| since.as_micros())
}

/// The line printed for one message.
fn line(update: &SubscribeUpdate, received_us: u128) -> (&'static str, usize, String) {
    let bytes = update.encoded_len();
    let (kind, [slot, what, version, signature, bank]) = match &update.update_oneof {
        Some(inner) => fields(inner),
        None => ("empty", ["-", "-", "-", "-", "-"].map(str::to_owned)),
    };
    let filters = update.filters.join(",");
    let text = format!(
        "{kind} slot={slot} what={what} wv={version} sig={signature} \
         filters={filters} bank={bank} bytes={bytes} recv_us={received_us}"
    );
    (kind, bytes, text)
}

async fn run(args: Args) -> Result<(), String> {
    let var = secrets::geyser_var(&args.chain);
    let value = std::env::var(&var).map_err(|_| format!("{var} is not set or not UTF-8"))?;
    let text = value.trim_matches(|c: char| c.is_ascii_whitespace());
    let endpoints = secrets::parse_geyser(&var, text).map_err(|errors| {
        let lines: Vec<String> = errors.iter().map(ToString::to_string).collect();
        lines.join("\n")
    })?;
    let primary = endpoints.iter().next().ok_or("no entry")?;
    let mut client = secrets::endpoint::geyser_connect(primary).await?;
    eprintln!("connected to {primary}");
    // Created only once connected, so a failed connect leaves no file.
    let mut out = match &args.out {
        Some(path) => Some(File::create_new(path).map_err(|e| format!("{path}: {e}"))?),
        None => None,
    };

    let (sender, receiver) = mpsc::channel(4);
    let first = [("first", args.accounts.as_slice())];
    sender
        .send(request(&first))
        .await
        .map_err(|_| "the request stream closed")?;
    let mut stream = client
        .subscribe(ReceiverStream::new(receiver))
        .await
        .map_err(|status| format!("subscribe refused on {primary}: {status}"))?
        .into_inner();

    let end = tokio::time::sleep(args.duration);
    tokio::pin!(end);
    let (add_accounts, add_after) = args.add.map_or((Vec::new(), None), |(accounts, after)| {
        (accounts, Some(after))
    });
    let add = tokio::time::sleep(add_after.unwrap_or(args.duration));
    tokio::pin!(add);
    let mut added = add_after.is_none();
    let mut totals: BTreeMap<&'static str, (u64, u64)> = BTreeMap::new();
    loop {
        tokio::select! {
            () = &mut end => break,
            () = &mut add, if !added => {
                added = true;
                let both = [("first", args.accounts.as_slice()), ("second", add_accounts.as_slice())];
                sender.send(request(&both)).await.map_err(|_| "the request stream closed")?;
                eprintln!("re-sent the request with the second filter");
            }
            message = stream.message() => {
                let update = match message {
                    Ok(Some(update)) => update,
                    Ok(None) => return Err(format!("{primary} ended the stream")),
                    Err(status) => return Err(format!("stream from {primary} failed: {status}")),
                };
                let (kind, bytes, text) = line(&update, now_us());
                println!("{text}");
                // Whether a provider leaves the filters as they are on a
                // ping-only request is one thing a run with this flag shows.
                if args.answer_pings && matches!(update.update_oneof, Some(UpdateOneof::Ping(_))) {
                    let ping = SubscribeRequest {
                        ping: Some(SubscribeRequestPing { id: 1 }),
                        ..SubscribeRequest::default()
                    };
                    sender.send(ping).await.map_err(|_| "the request stream closed")?;
                }
                if let Some(file) = out.as_mut() {
                    writeln!(file, "{text}").map_err(|e| e.to_string())?;
                }
                let total = totals.entry(kind).or_default();
                total.0 += 1;
                total.1 += u64::try_from(bytes).unwrap_or(u64::MAX);
            }
        }
    }
    for (kind, (messages, bytes)) in &totals {
        println!("total {kind} messages={messages} bytes={bytes}");
    }
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    let args = match parse_args(std::env::args().skip(1)) {
        Ok(args) => args,
        Err(error) => {
            eprintln!("geyser_capture: {error}\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    match run(args).await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("geyser_capture: {error}");
            ExitCode::FAILURE
        }
    }
}
