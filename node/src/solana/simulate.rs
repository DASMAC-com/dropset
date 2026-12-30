//! The two calls the fixture capture makes that the running node does not:
//! an account read no older than a slot, and a simulated transaction. Both
//! at `confirmed`, so no later read lands on a fork the first did not see,
//! and both as backfill, so a rate limit is waited out.

use std::time::Duration;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use serde_json::{json, Value};

use super::limit::Class;
use super::rpc::{solana_only, Call, SolanaRpc, MAX_ACCOUNTS};
use super::{parse, Account, AccountsRead, RpcError, TokenBalance};
use crate::manifest::Address;

/// The node software's code for a slot it has not reached yet, which a
/// provider balancing over several machines answers now and then.
const BEHIND: i64 = -32016;

/// How often, and how many times, a read waits for the slot it needs.
const BEHIND_WAIT: Duration = Duration::from_millis(500);
const BEHIND_WAITS: u32 = 40;

/// Why a simulated transaction failed.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Refusal {
    /// The failing instruction's place and the program's own error code,
    /// when it is one.
    pub custom: Option<(u64, u64)>,
    /// The provider's error value, as text.
    pub text: String,
}

/// What a simulated transaction did.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Simulated {
    /// The slot whose state it ran on.
    pub slot: u64,
    pub refusal: Option<Refusal>,
    pub logs: Vec<String>,
    /// The watched accounts after it, in the order asked.
    pub accounts: Vec<(Address, Option<Account>)>,
    pub pre_tokens: Vec<TokenBalance>,
    pub post_tokens: Vec<TokenBalance>,
}

impl SolanaRpc<'_> {
    /// The accounts at `addresses`, read at one slot no older than
    /// `min_slot`.
    pub async fn read_since(
        &self,
        addresses: &[Address],
        min_slot: u64,
    ) -> Result<AccountsRead, RpcError> {
        if addresses.len() > MAX_ACCOUNTS {
            return Err(RpcError::Caller("more than 100 addresses"));
        }
        solana_only(addresses)?;
        let options = json!({
            "commitment": "confirmed",
            "encoding": "base64",
            "minContextSlot": min_slot,
        });
        let result = self
            .reached("getMultipleAccounts", json!([texts(addresses), options]))
            .await?;
        parse::accounts(&result, addresses).map_err(RpcError::Malformed)
    }

    /// Simulates the serialized `transaction` on a slot no older than
    /// `min_slot`, its signatures unchecked and its blockhash replaced, and
    /// returns the accounts at `watch` as it left them.
    pub async fn simulate(
        &self,
        transaction: &[u8],
        watch: &[Address],
        min_slot: u64,
    ) -> Result<Simulated, RpcError> {
        solana_only(watch)?;
        let options = json!({
            "accounts": {"addresses": texts(watch), "encoding": "base64"},
            "commitment": "confirmed",
            "encoding": "base64",
            "minContextSlot": min_slot,
            "replaceRecentBlockhash": true,
            "sigVerify": false,
        });
        let result = self
            .reached(
                "simulateTransaction",
                json!([STANDARD.encode(transaction), options]),
            )
            .await?;
        parse::simulated(&result, watch).map_err(RpcError::Malformed)
    }

    /// One call, made again while the provider has not reached the slot.
    async fn reached(&self, method: &'static str, params: Value) -> Result<Value, RpcError> {
        let call = Call {
            class: Class::Backfill,
            method,
            params,
            null_not_served: false,
        };
        let mut waits = 0;
        loop {
            match self.call(&call).await {
                Err(RpcError::Answered { code: BEHIND, .. }) if waits < BEHIND_WAITS => {
                    waits = u32::saturating_add(waits, 1);
                    tokio::time::sleep(BEHIND_WAIT).await;
                }
                answer => return answer,
            }
        }
    }
}

fn texts(addresses: &[Address]) -> Vec<String> {
    addresses.iter().map(ToString::to_string).collect()
}
