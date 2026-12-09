//! The chain as a command sees it: the few RPC calls the tool makes, behind
//! one trait so the command shell's failure paths are testable without an
//! endpoint, and their [`RpcClient`] implementation.
//!
//! Every error is described without the endpoint. A transport failure's text
//! appends the full request URL, and a mainnet endpoint commonly embeds an
//! API key in it, so it is reduced to a fixed message; a node's own error
//! passes through only when its text carries no URL at all
//! ([`describe_rpc_error`]).

use anyhow::{anyhow, Result};
use solana_client::client_error::{ClientError, ClientErrorKind};
use solana_client::rpc_client::RpcClient;
use solana_client::rpc_config::{RpcSendTransactionConfig, RpcSimulateTransactionConfig};
use solana_commitment_config::CommitmentConfig;
use solana_message::Hash;
use solana_pubkey::Pubkey;
use solana_signature::Signature;
use solana_transaction::Transaction;
use std::time::Duration;

/// How long one RPC request may take.
const RPC_TIMEOUT: Duration = Duration::from_secs(30);

/// One account as a plan reads it: its owner program and data.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FreshAccount {
    pub owner: Pubkey,
    pub data: Vec<u8>,
}

/// What an unsigned simulation of a transaction reported.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Simulation {
    /// The transaction error, when the program would reject it.
    pub err: Option<String>,
    pub logs: Vec<String>,
    pub units: Option<u64>,
}

/// A sent transaction's status at the client's commitment.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Status {
    /// Not seen yet.
    Pending,
    /// Landed and succeeded.
    Confirmed,
    /// Landed and failed on chain (its fee is charged).
    Failed(String),
}

/// The RPC calls a command makes. Every method is one request.
pub trait Chain {
    fn genesis_hash(&self) -> Result<String>;
    /// `Ok(None)` is an absent account; a failed read is an error, never an
    /// absence, so a throttled endpoint cannot read as "nothing here".
    fn account(&self, address: &Pubkey) -> Result<Option<FreshAccount>>;
    fn balance(&self, address: &Pubkey) -> Result<u64>;
    /// The latest blockhash and the last block height it is valid at.
    fn latest_blockhash(&self) -> Result<(Hash, u64)>;
    fn block_height(&self) -> Result<u64>;
    /// Simulate `tx` unsigned against current state.
    fn simulate(&self, tx: &Transaction) -> Result<Simulation>;
    /// Send a signed `tx` without waiting for it.
    fn send(&self, tx: &Transaction) -> Result<Signature>;
    fn status(&self, signature: &Signature) -> Result<Status>;
}

/// An `RpcClient` at the `confirmed` commitment, pointed at `url`.
pub fn rpc(url: &str) -> RpcClient {
    RpcClient::new_with_timeout_and_commitment(
        url.to_string(),
        RPC_TIMEOUT,
        CommitmentConfig::confirmed(),
    )
}

/// A failed RPC call, described without the endpoint.
///
/// A node's own error passes through, unless its text carries a URL at all:
/// the client wraps some transport failures as an RPC error (an account read
/// reports `AccountNotFound: … error sending request for url (…)`), so the
/// kind alone does not prove the text is URL-free.
pub fn describe_rpc_error(err: &ClientError) -> String {
    let text = err.to_string();
    let node_error = matches!(
        err.kind(),
        ClientErrorKind::RpcError(_)
            | ClientErrorKind::TransactionError(_)
            | ClientErrorKind::SigningError(_)
    );
    if node_error && !text.contains("://") {
        return text;
    }
    "RPC transport error (detail withheld: it can carry the endpoint URL, which commonly \
     embeds a key)"
        .to_string()
}

fn described(what: &str) -> impl Fn(ClientError) -> anyhow::Error + '_ {
    move |e| anyhow!("{what}: {}", describe_rpc_error(&e))
}

impl Chain for RpcClient {
    fn genesis_hash(&self) -> Result<String> {
        Ok(self
            .get_genesis_hash()
            .map_err(described("genesis hash"))?
            .to_string())
    }

    fn account(&self, address: &Pubkey) -> Result<Option<FreshAccount>> {
        let response = self
            .get_account_with_commitment(address, self.commitment())
            .map_err(described("account read"))?;
        Ok(response.value.map(|a| FreshAccount {
            owner: a.owner,
            data: a.data,
        }))
    }

    fn balance(&self, address: &Pubkey) -> Result<u64> {
        self.get_balance(address).map_err(described("balance"))
    }

    fn latest_blockhash(&self) -> Result<(Hash, u64)> {
        self.get_latest_blockhash_with_commitment(self.commitment())
            .map_err(described("latest blockhash"))
    }

    fn block_height(&self) -> Result<u64> {
        self.get_block_height().map_err(described("block height"))
    }

    fn simulate(&self, tx: &Transaction) -> Result<Simulation> {
        let config = RpcSimulateTransactionConfig {
            sig_verify: false,
            replace_recent_blockhash: true,
            commitment: Some(self.commitment()),
            ..RpcSimulateTransactionConfig::default()
        };
        let value = self
            .simulate_transaction_with_config(tx, config)
            .map_err(described("simulation"))?
            .value;
        Ok(Simulation {
            err: value.err.map(|e| format!("{e:?}")),
            logs: value.logs.unwrap_or_default(),
            units: value.units_consumed,
        })
    }

    fn send(&self, tx: &Transaction) -> Result<Signature> {
        // Preflight is skipped: the shell has just simulated the same
        // instructions, and a preflight failure would read as a send failure.
        let config = RpcSendTransactionConfig {
            skip_preflight: true,
            ..RpcSendTransactionConfig::default()
        };
        self.send_transaction_with_config(tx, config)
            .map_err(described("send"))
    }

    fn status(&self, signature: &Signature) -> Result<Status> {
        let status = self
            .get_signature_status_with_commitment(signature, self.commitment())
            .map_err(described("signature status"))?;
        Ok(match status {
            None => Status::Pending,
            Some(Ok(())) => Status::Confirmed,
            Some(Err(e)) => Status::Failed(e.to_string()),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_failed_read_never_carries_the_endpoint_url() {
        let client = rpc("http://127.0.0.1:1/?api-key=LeakedToken");
        for err in [
            client.genesis_hash().unwrap_err(),
            client.account(&Pubkey::new_unique()).unwrap_err(),
            client.balance(&Pubkey::new_unique()).unwrap_err(),
        ] {
            let msg = format!("{err:#}");
            assert!(
                !msg.contains("LeakedToken") && !msg.contains("127.0.0.1"),
                "{msg}"
            );
        }
    }
}
