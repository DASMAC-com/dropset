//! The log stream's types, and the parser for one log of an
//! `eth_subscribe` logs notification.

use std::str::FromStr;
use std::sync::Arc;

use alloy_primitives::{Address, Bytes, B256};
use serde_json::{Map, Value};

use crate::model::UnixMicros;

/// The largest log message the parser reads; a longer one is `Invalid`.
const MAX_MESSAGE_BYTES: usize = 4 * 1024 * 1024;

/// The most topics an EVM log carries (`LOG0` to `LOG4`).
const MAX_TOPICS: usize = 4;

/// A block, named by its number and its hash together. Two rival blocks
/// can share a number, so a bare number never names one.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct BlockRef {
    pub number: u64,
    pub hash: B256,
}

/// One log as the provider pushed it.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct ChainLog {
    pub block: BlockRef,
    pub log_index: u32,
    pub tx_hash: B256,
    pub address: Address,
    pub topics: Vec<B256>,
    pub data: Bytes,
    pub received: UnixMicros,
    /// The log object handed to `parse`, exactly as the provider sent it.
    pub raw: Arc<str>,
}

/// Which logs a stream carries: those from one of `addresses` whose
/// topics match position by position, an empty position matching any.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct LogFilter {
    pub addresses: Vec<Address>,
    pub topics: [Vec<B256>; 4],
}

/// What a stream delivers. `Lost` is always its last event.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum LogEvent {
    Log(ChainLog),
    /// A log of a block the chain replaced, sent again marked removed.
    Removed(ChainLog),
    Lost(LostCause),
}

/// Why a stream ended. Every cause means the same to a consumer (exclude
/// the market, then resync); the cause is for the log line.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum LostCause {
    Disconnected,
    Failover,
    OutOfOrder,
    Invalid,
    Stalled,
    /// The stream's queue of events was full.
    Lagged,
    Shutdown,
}

/// Whether the chain is producing blocks.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum ChainStatus {
    Live,
    Halted { since: UnixMicros, height: u64 },
}

impl LogFilter {
    /// A filter over `addresses`, refusing an empty list: a stream of
    /// every contract's logs is never wanted.
    pub fn new(addresses: Vec<Address>, topics: [Vec<B256>; 4]) -> Option<LogFilter> {
        if addresses.is_empty() {
            return None;
        }
        Some(LogFilter { addresses, topics })
    }
}

impl ChainLog {
    /// Parses the JSON log object of a logs notification, returning the
    /// log and its `removed` flag (absent means false). A message over
    /// 4 MB, one that does not parse, one with more than four topics (the
    /// most an EVM log carries), or a pending log (no block hash, block
    /// number or log index) is `Invalid`.
    pub fn parse(raw: Arc<str>, received: UnixMicros) -> Result<(ChainLog, bool), LostCause> {
        if raw.len() > MAX_MESSAGE_BYTES {
            return Err(LostCause::Invalid);
        }
        let value: Value = serde_json::from_str(&raw).map_err(|_| LostCause::Invalid)?;
        let object = value.as_object().ok_or(LostCause::Invalid)?;
        let removed = match object.get("removed") {
            None => false,
            Some(flag) => flag.as_bool().ok_or(LostCause::Invalid)?,
        };
        let topics = object
            .get("topics")
            .and_then(Value::as_array)
            .filter(|topics| topics.len() <= MAX_TOPICS)
            .ok_or(LostCause::Invalid)?
            .iter()
            .map(|topic| topic.as_str().and_then(|text| B256::from_str(text).ok()))
            .collect::<Option<Vec<B256>>>()
            .ok_or(LostCause::Invalid)?;
        let log = ChainLog {
            block: BlockRef {
                number: quantity(object, "blockNumber")?,
                hash: hex_field(object, "blockHash")?,
            },
            log_index: u32::try_from(quantity(object, "logIndex")?)
                .map_err(|_| LostCause::Invalid)?,
            tx_hash: hex_field(object, "transactionHash")?,
            address: hex_field(object, "address")?,
            topics,
            data: hex_field(object, "data")?,
            received,
            raw,
        };
        Ok((log, removed))
    }
}

/// A hex field of a fixed or byte type. A missing or `null` field, as a
/// pending log carries, is `Invalid`.
fn hex_field<T: FromStr>(object: &Map<String, Value>, key: &str) -> Result<T, LostCause> {
    let text = object
        .get(key)
        .and_then(Value::as_str)
        .ok_or(LostCause::Invalid)?;
    T::from_str(text).map_err(|_| LostCause::Invalid)
}

/// A JSON-RPC quantity: `0x` and one to sixteen hex digits.
fn quantity(object: &Map<String, Value>, key: &str) -> Result<u64, LostCause> {
    let text = object
        .get(key)
        .and_then(Value::as_str)
        .ok_or(LostCause::Invalid)?;
    let digits = text.strip_prefix("0x").ok_or(LostCause::Invalid)?;
    if digits.is_empty() || digits.len() > 16 || !digits.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(LostCause::Invalid);
    }
    u64::from_str_radix(digits, 16).map_err(|_| LostCause::Invalid)
}

#[cfg(test)]
#[allow(
    clippy::indexing_slicing,
    clippy::unwrap_used,
    reason = "a test panics to fail"
)]
mod tests {
    use super::*;

    const HASH_A: &str = "0x00000000000000000000000000000000000000000000000000000000000000aa";
    const HASH_B: &str = "0x00000000000000000000000000000000000000000000000000000000000000bb";
    const TOPIC: &str = "0x00000000000000000000000000000000000000000000000000000000000000cc";
    const POOL: &str = "0x00000000000000000000000000000000000000dd";

    fn message(fields: &[(&str, Value)]) -> Arc<str> {
        let mut object = Map::new();
        object.insert("address".into(), POOL.into());
        object.insert("blockHash".into(), HASH_A.into());
        object.insert("blockNumber".into(), "0x1b4".into());
        object.insert("data".into(), "0x0102".into());
        object.insert("logIndex".into(), "0x3".into());
        object.insert("topics".into(), Value::Array(vec![TOPIC.into()]));
        object.insert("transactionHash".into(), HASH_B.into());
        for (key, value) in fields {
            object.insert((*key).into(), value.clone());
        }
        Arc::from(Value::Object(object).to_string())
    }

    #[test]
    fn parses_a_log_and_keeps_the_raw_message() {
        let raw = message(&[]);
        let (log, removed) = ChainLog::parse(raw.clone(), UnixMicros(7)).unwrap();
        assert!(!removed);
        assert_eq!(log.block.number, 436);
        assert_eq!(log.block.hash, B256::from_str(HASH_A).unwrap());
        assert_eq!(log.log_index, 3);
        assert_eq!(log.tx_hash, B256::from_str(HASH_B).unwrap());
        assert_eq!(log.address, Address::from_str(POOL).unwrap());
        assert_eq!(log.topics, vec![B256::from_str(TOPIC).unwrap()]);
        assert_eq!(log.data.as_ref(), &[1, 2]);
        assert_eq!(log.received, UnixMicros(7));
        assert_eq!(log.raw, raw);
    }

    #[test]
    fn reads_the_removed_flag() {
        let raw = message(&[("removed", Value::Bool(true))]);
        assert!(ChainLog::parse(raw, UnixMicros(0)).unwrap().1);
        let raw = message(&[("removed", Value::Bool(false))]);
        assert!(!ChainLog::parse(raw, UnixMicros(0)).unwrap().1);
        let raw = message(&[("removed", "yes".into())]);
        assert_eq!(ChainLog::parse(raw, UnixMicros(0)), Err(LostCause::Invalid));
    }

    #[test]
    fn a_pending_log_is_invalid() {
        for key in ["blockHash", "blockNumber", "logIndex"] {
            let raw = message(&[(key, Value::Null)]);
            assert_eq!(
                ChainLog::parse(raw, UnixMicros(0)),
                Err(LostCause::Invalid),
                "{key}"
            );
        }
    }

    #[test]
    fn four_topics_is_the_most() {
        let raw = message(&[("topics", Value::Array(vec![TOPIC.into(); 4]))]);
        assert_eq!(
            ChainLog::parse(raw, UnixMicros(0)).unwrap().0.topics.len(),
            4
        );
    }

    #[test]
    fn a_malformed_message_is_invalid() {
        let bad: [(&str, Value); 7] = [
            ("blockNumber", "436".into()),
            ("blockNumber", "0x".into()),
            ("blockNumber", "0x+1".into()),
            ("logIndex", "0x100000000".into()),
            ("address", "0x12".into()),
            ("topics", Value::Array(vec![1.into()])),
            ("topics", Value::Array(vec![TOPIC.into(); 5])),
        ];
        for (key, value) in bad {
            let raw = message(&[(key, value.clone())]);
            assert_eq!(
                ChainLog::parse(raw, UnixMicros(0)),
                Err(LostCause::Invalid),
                "{value}"
            );
        }
        assert_eq!(
            ChainLog::parse(Arc::from("not json"), UnixMicros(0)),
            Err(LostCause::Invalid)
        );
        assert_eq!(
            ChainLog::parse(Arc::from("[]"), UnixMicros(0)),
            Err(LostCause::Invalid)
        );
    }

    #[test]
    fn a_message_over_four_megabytes_is_invalid() {
        let padding = "0".repeat(MAX_MESSAGE_BYTES);
        let raw = message(&[("data", format!("0x{padding}").into())]);
        assert_eq!(ChainLog::parse(raw, UnixMicros(0)), Err(LostCause::Invalid));
    }

    #[test]
    fn a_filter_needs_an_address() {
        assert_eq!(LogFilter::new(Vec::new(), Default::default()), None);
        let pool = Address::from_str(POOL).unwrap();
        let filter = LogFilter::new(vec![pool], Default::default()).unwrap();
        assert_eq!(filter.addresses, vec![pool]);
    }
}
