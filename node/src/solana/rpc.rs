//! The JSON-RPC client over one chain's RPC list: each read is one request
//! on the entry the cursor names, moved on by a failure's cause.

use std::collections::HashMap;
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use serde_json::{json, Value};

use super::limit::{Class, Limit};
use super::{parse, tame, AccountsRead, BlockRead, ChainTx, Detail, Position, RpcError};
use super::{Signature, SignaturePage};
use crate::manifest::Address;
use crate::secrets::endpoint::{self, Posted};
use crate::secrets::failover::{Failover, FailoverCause, Next};
use crate::secrets::{RpcEndpoint, RpcEndpoints, RpcSide};

/// The most addresses one account read takes.
pub const MAX_ACCOUNTS: usize = 100;

/// The most signatures one page lists.
pub const MAX_PAGE: usize = 1_000;

/// How many rate-limit answers a backfill request waits out on one entry
/// before it gives up, and the wait when the answer names none.
const BACKFILL_WAITS: u32 = 60;
const BACKFILL_WAIT: Duration = Duration::from_secs(1);

/// The node software's codes for a skipped slot: a real absence.
const SKIPPED: [i64; 2] = [-32007, -32009];

/// Its codes for history the entry does not serve: a block cleaned up or
/// not available, a slot or transaction history not available, long-term
/// storage unreachable. Each moves the cursor.
const NOT_SERVED: [i64; 5] = [-32001, -32004, -32011, -32014, -32019];

/// One request, as sent to whichever entry.
pub(super) struct Call {
    pub class: Class,
    pub method: &'static str,
    pub params: Value,
    /// Whether a null result means the entry does not serve what was
    /// asked: a block or transaction a listing named.
    pub null_not_served: bool,
}

/// What one entry made of a request.
pub(super) enum Fail {
    /// A failure with a cause, which moves the cursor, and its error.
    Moves(FailoverCause, String),
    /// An answer that leaves the cursor where it is.
    Stays(RpcError),
}

/// One chain's JSON-RPC client. Shared by every caller on the chain, so
/// they share its cursor and its hosts' rate limits.
pub struct SolanaRpc<'a> {
    http: reqwest::Client,
    endpoints: &'a RpcEndpoints,
    cursor: Mutex<Failover<'a, RpcEndpoint>>,
    /// One limit per provider host, by host and port.
    limits: HashMap<String, Limit>,
    /// Where each cursor move's line goes.
    log: Box<dyn Fn(&str) + Send + Sync + 'a>,
}

impl<'a> SolanaRpc<'a> {
    /// A client for `chain` over its list, every host limited to `rps`
    /// requests a second, each cursor move's line handed to `log`.
    pub fn new(
        chain: &str,
        endpoints: &'a RpcEndpoints,
        rps: u32,
        log: Box<dyn Fn(&str) + Send + Sync + 'a>,
    ) -> Result<SolanaRpc<'a>, String> {
        let limits = endpoints
            .iter()
            .map(|entry| (entry.http.to_string(), Limit::new(rps)))
            .collect();
        Ok(SolanaRpc {
            http: endpoint::rpc_http()?,
            endpoints,
            cursor: Mutex::new(Failover::new(chain, endpoints)),
            limits,
            log,
        })
    }

    /// The list, in order, for a caller that asks each entry alone.
    pub fn endpoints(&self) -> &'a RpcEndpoints {
        self.endpoints
    }

    fn cursor(&self) -> MutexGuard<'_, Failover<'a, RpcEndpoint>> {
        self.cursor.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The entry in use, or entry 1 of a new round.
    fn entry(&self) -> &'a RpcEndpoint {
        let mut cursor = self.cursor();
        match cursor.current() {
            Some(entry) => entry,
            None => cursor.start(),
        }
    }

    /// The accounts at `addresses`, each present or absent, and the slot
    /// they were read at: one `getMultipleAccounts` at `processed`.
    pub async fn read_accounts(&self, addresses: &[Address]) -> Result<AccountsRead, RpcError> {
        if addresses.len() > MAX_ACCOUNTS {
            return Err(RpcError::Caller("more than 100 addresses"));
        }
        solana_only(addresses)?;
        let keys: Vec<String> = addresses.iter().map(ToString::to_string).collect();
        let call = Call {
            class: Class::Live,
            method: "getMultipleAccounts",
            params: json!([keys, {"commitment": "processed", "encoding": "base64"}]),
            null_not_served: false,
        };
        let result = self.call(&call).await?;
        parse::accounts(&result, addresses).map_err(RpcError::Malformed)
    }

    /// Up to `limit` of `address`'s signatures, newest first, from just
    /// before `before`, or from the newest with none, at `finalized`.
    pub async fn signatures(
        &self,
        address: Address,
        before: Option<Position>,
        limit: usize,
    ) -> Result<SignaturePage, RpcError> {
        let result = self.call(&signatures_call(address, before, limit)?).await?;
        parse::signatures(&result, limit).map_err(RpcError::Malformed)
    }

    /// The block at `slot`, at `finalized`, or its absence when the slot
    /// was skipped.
    pub async fn block(&self, slot: u64, detail: Detail) -> Result<BlockRead, RpcError> {
        let answer = self.call(&block_call(slot, detail)).await;
        block_read(answer, slot, detail)
    }

    /// The transaction `signature` names, at `finalized`. The signature is
    /// one a listing named: a null answer is taken as history the entry
    /// does not serve, so a signature the chain never saw tries every entry
    /// and ends in `AllFailed`.
    pub async fn transaction(&self, signature: Signature) -> Result<ChainTx, RpcError> {
        let call = Call {
            class: Class::Backfill,
            method: "getTransaction",
            params: json!([
                signature.to_string(),
                {"commitment": "finalized", "encoding": "json", "maxSupportedTransactionVersion": 0},
            ]),
            null_not_served: true,
        };
        let result = self.call(&call).await?;
        parse::transaction(&result).map_err(RpcError::Malformed)
    }

    /// `call` on the entry the cursor names, moving it on each failure
    /// with a cause until an entry answers or the round ends. One call
    /// makes at most one request per entry, so a caller that follows the
    /// rounds other callers start (`Next::Stay`) still ends.
    pub(super) async fn call(&self, call: &Call) -> Result<Value, RpcError> {
        let mut entry = self.entry();
        let mut failures = 0;
        loop {
            match self.on_entry(entry, call).await {
                Ok(result) => {
                    self.cursor().connected();
                    return Ok(result);
                }
                Err(Fail::Stays(error)) => return Err(error),
                Err(Fail::Moves(cause, error)) => {
                    let moved = self.cursor().failed(entry, RpcSide::Http, cause);
                    if let Some(line) = moved.line {
                        (self.log)(&format!("{line} ({error})"));
                    }
                    failures = usize::saturating_add(failures, 1);
                    if failures >= self.endpoints.iter().count() {
                        return Err(RpcError::AllFailed);
                    }
                    entry = match moved.next {
                        Next::Try(next) => next,
                        Next::Stay => self.entry(),
                        Next::Backoff => return Err(RpcError::AllFailed),
                    };
                }
            }
        }
    }

    /// `call` on `entry` alone, under its host's limit. A rate-limit answer
    /// to a backfill is waited out here, on the same entry.
    pub(super) async fn on_entry(&self, entry: &RpcEndpoint, call: &Call) -> Result<Value, Fail> {
        let body = json!({"jsonrpc": "2.0", "id": 1, "method": call.method, "params": call.params})
            .to_string()
            .into_bytes();
        let mut waits = 0;
        loop {
            if let Some(limit) = self.limits.get(&entry.http.to_string()) {
                limit.take(call.class).await;
            }
            let posted = endpoint::rpc_post(&self.http, &entry.http, body.clone()).await;
            match answer(posted, call.null_not_served) {
                Err(Waited::RateLimited(wait)) if call.class == Class::Backfill => {
                    if waits >= BACKFILL_WAITS {
                        return Err(Fail::Stays(RpcError::RateLimited));
                    }
                    waits = waits.saturating_add(1);
                    tokio::time::sleep(wait.unwrap_or(BACKFILL_WAIT)).await;
                }
                Err(Waited::RateLimited(_)) => {
                    return Err(Fail::Moves(FailoverCause::RateLimit, "HTTP 429".to_owned()))
                }
                Err(Waited::Fail(fail)) => return Err(fail),
                Ok(result) => return Ok(result),
            }
        }
    }
}

/// A failed answer, a rate limit kept apart so a backfill can wait it out.
enum Waited {
    /// HTTP 429, and the wait its `Retry-After` asked for.
    RateLimited(Option<Duration>),
    Fail(Fail),
}

/// The `result` of one answer, or how it failed.
fn answer(posted: Posted, null_not_served: bool) -> Result<Value, Waited> {
    let (status, retry_after, body) = match posted {
        Posted::Failed { cause, error } => return Err(Waited::Fail(Fail::Moves(cause, error))),
        Posted::Answered {
            status,
            retry_after,
            body,
        } => (status, retry_after, body),
    };
    match FailoverCause::from_status(status) {
        Some(FailoverCause::RateLimit) => return Err(Waited::RateLimited(retry_after)),
        Some(cause) => return Err(Waited::Fail(Fail::Moves(cause, format!("HTTP {status}")))),
        None if status != 200 => return Err(Waited::Fail(Fail::Stays(RpcError::Status(status)))),
        None => {}
    }
    let stays = |error| Err(Waited::Fail(Fail::Stays(error)));
    let Ok(mut value) = serde_json::from_slice::<Value>(&body) else {
        return stays(RpcError::Malformed("not JSON".to_owned()));
    };
    if let Some(error) = value.get("error") {
        let code = error
            .get("code")
            .and_then(Value::as_i64)
            .unwrap_or_default();
        let message = tame(
            error
                .get("message")
                .and_then(Value::as_str)
                .unwrap_or_default(),
        );
        if NOT_SERVED.contains(&code) {
            let error = format!("error {code}: {message}");
            return Err(Waited::Fail(Fail::Moves(FailoverCause::NotServed, error)));
        }
        return stays(RpcError::Answered { code, message });
    }
    match value.get_mut("result").map(Value::take) {
        None => stays(RpcError::Malformed("no `result`".to_owned())),
        Some(Value::Null) if null_not_served => {
            let error = "a null result".to_owned();
            Err(Waited::Fail(Fail::Moves(FailoverCause::NotServed, error)))
        }
        Some(result) => Ok(result),
    }
}

/// Refuses any address that is not a Solana one.
pub(super) fn solana_only(addresses: &[Address]) -> Result<(), RpcError> {
    if addresses.iter().all(|a| matches!(a, Address::Solana(_))) {
        Ok(())
    } else {
        Err(RpcError::Caller("not a Solana address"))
    }
}

/// The `getSignaturesForAddress` request for one page.
pub(super) fn signatures_call(
    address: Address,
    before: Option<Position>,
    limit: usize,
) -> Result<Call, RpcError> {
    if !(1..=MAX_PAGE).contains(&limit) {
        return Err(RpcError::Caller("a page of 1 to 1,000 signatures"));
    }
    solana_only(&[address])?;
    let mut options = json!({"commitment": "finalized", "limit": limit});
    if let (Some(position), Some(map)) = (before, options.as_object_mut()) {
        map.insert("before".to_owned(), json!(position.signature.to_string()));
    }
    Ok(Call {
        class: Class::Backfill,
        method: "getSignaturesForAddress",
        params: json!([address.to_string(), options]),
        null_not_served: false,
    })
}

/// The `getBlock` request for `slot`.
pub(super) fn block_call(slot: u64, detail: Detail) -> Call {
    let details = match detail {
        Detail::Signatures => "signatures",
        Detail::Full => "full",
    };
    Call {
        class: Class::Backfill,
        method: "getBlock",
        params: json!([slot, {
            "commitment": "finalized",
            "encoding": "json",
            "maxSupportedTransactionVersion": 0,
            "rewards": false,
            "transactionDetails": details,
        }]),
        null_not_served: true,
    }
}

/// A `getBlock` answer: a skipped slot's error is its absence.
pub(super) fn block_read(
    answer: Result<Value, RpcError>,
    slot: u64,
    detail: Detail,
) -> Result<BlockRead, RpcError> {
    match answer {
        Ok(result) => parse::block(&result, slot, detail)
            .map(BlockRead::Block)
            .map_err(RpcError::Malformed),
        Err(RpcError::Answered { code, .. }) if SKIPPED.contains(&code) => Ok(BlockRead::Skipped),
        Err(error) => Err(error),
    }
}
