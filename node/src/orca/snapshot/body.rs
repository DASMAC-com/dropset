//! A Whirlpool copy as the JSON body its stored sample holds, and the way
//! back, side by side. See `docs/node/records.md`, "The database".
//!
//! The body holds what a quote reads and what the row's columns do not: of
//! the pool account seven values, of a tick its index and net liquidity. The
//! decoder fills the rest with zeros. A whole number is a string of digits,
//! since a JSON number past 2^53 is misread by many readers; `format` and
//! the chain time pair are numbers.

use std::iter::successors;
use std::str::FromStr;
use std::sync::Arc;
use std::{error, fmt};

use orca_whirlpools_client::{Whirlpool, WhirlpoolRewardInfo};
use orca_whirlpools_core::{
    AdaptiveFeeConstantsFacade, AdaptiveFeeVariablesFacade, OracleFacade, TickArrayFacade,
    TickFacade, TransferFee, TICK_ARRAY_SIZE,
};
use serde_json::{json, Value};
use solana_pubkey::Pubkey;

use super::{evenly_spaced, WhirlpoolSnapshot};
use crate::model::{MarketId, StateVersion, UnixMicros};
use crate::orca::accounts::has_adaptive_fee;
use crate::orca::arrays::{ArrayState, HeldArray};

/// The word a Whirlpool sample's `kind` column holds.
pub const KIND: &str = "whirlpool";

/// The body's format, raised when its encoding changes.
pub const FORMAT: u64 = 1;

/// The ticks of an array starting at `start`, as their indexes, ascending.
fn tick_indexes(start: i32, tick_spacing: u16) -> impl Iterator<Item = i64> {
    successors(Some(i64::from(start)), move |tick| {
        tick.checked_add(i64::from(tick_spacing))
    })
    .take(TICK_ARRAY_SIZE)
}

fn array_body(held: &HeldArray, tick_spacing: u16) -> Value {
    let start = held.start.to_string();
    match &held.state {
        ArrayState::Absent => json!({ "start": start, "state": "absent" }),
        ArrayState::Pending => json!({ "start": start, "state": "pending" }),
        ArrayState::Present(array) => {
            let ticks: Vec<[String; 2]> = tick_indexes(held.start, tick_spacing)
                .zip(&array.ticks)
                .filter(|(_, tick)| tick.initialized)
                .map(|(index, tick)| [index.to_string(), tick.liquidity_net.to_string()])
                .collect();
            json!({ "start": start, "state": "present", "ticks": ticks })
        }
    }
}

fn oracle_body(oracle: &OracleFacade) -> Value {
    // Taken apart whole, so a field the crate adds does not compile until stored.
    let OracleFacade {
        trade_enable_timestamp,
        adaptive_fee_constants:
            AdaptiveFeeConstantsFacade {
                filter_period,
                decay_period,
                reduction_factor,
                adaptive_fee_control_factor,
                max_volatility_accumulator,
                tick_group_size,
                major_swap_threshold_ticks,
            },
        adaptive_fee_variables:
            AdaptiveFeeVariablesFacade {
                last_reference_update_timestamp,
                last_major_swap_timestamp,
                volatility_reference,
                tick_group_index_reference,
                volatility_accumulator,
            },
    } = oracle;
    json!({
        "trade_enable_timestamp": trade_enable_timestamp.to_string(),
        "adaptive_fee_constants": {
            "filter_period": filter_period.to_string(),
            "decay_period": decay_period.to_string(),
            "reduction_factor": reduction_factor.to_string(),
            "adaptive_fee_control_factor": adaptive_fee_control_factor.to_string(),
            "max_volatility_accumulator": max_volatility_accumulator.to_string(),
            "tick_group_size": tick_group_size.to_string(),
            "major_swap_threshold_ticks": major_swap_threshold_ticks.to_string(),
        },
        "adaptive_fee_variables": {
            "last_reference_update_timestamp": last_reference_update_timestamp.to_string(),
            "last_major_swap_timestamp": last_major_swap_timestamp.to_string(),
            "volatility_reference": volatility_reference.to_string(),
            "tick_group_index_reference": tick_group_index_reference.to_string(),
            "volatility_accumulator": volatility_accumulator.to_string(),
        },
    })
}

fn fee_body(fee: TransferFee) -> Value {
    json!({ "fee_bps": fee.fee_bps.to_string(), "max_fee": fee.max_fee.to_string() })
}

/// The copy's body, format 1, as JSON text.
pub fn encode(copy: &WhirlpoolSnapshot) -> String {
    let pool = &copy.pool;
    let arrays: Vec<Value> = copy
        .arrays
        .iter()
        .map(|held| array_body(held, pool.tick_spacing))
        .collect();
    json!({
        "format": FORMAT,
        "pool": {
            "tick_spacing": pool.tick_spacing.to_string(),
            "fee_tier_index_seed": u16::from_le_bytes(pool.fee_tier_index_seed).to_string(),
            "fee_rate": pool.fee_rate.to_string(),
            "protocol_fee_rate": pool.protocol_fee_rate.to_string(),
            "liquidity": pool.liquidity.to_string(),
            "sqrt_price": pool.sqrt_price.to_string(),
            "tick_current_index": pool.tick_current_index.to_string(),
        },
        "arrays": arrays,
        "oracle": copy.oracle.as_ref().map(oracle_body),
        "transfer_fee_a": copy.transfer_fee_a.map(fee_body),
        "transfer_fee_b": copy.transfer_fee_b.map(fee_body),
        "epoch": copy.epoch.to_string(),
        "base_is_a": copy.base_is_a,
        "chain_time": copy.chain_time,
        "chain_time_read": copy.chain_time_read.0,
    })
    .to_string()
}

/// A stored pool sample's columns, as a copy is read back from them.
#[derive(Clone, Debug)]
pub struct StoredPool<'a> {
    pub market: MarketId,
    pub version: StateVersion,
    pub received: UnixMicros,
    pub base_decimals: u8,
    pub quote_decimals: u8,
    /// The `kind` column.
    pub kind: &'a str,
    /// The `body` column, as JSON text.
    pub body: &'a str,
}

/// Why a stored row is refused. It refuses that row alone; the reader goes
/// on to the next.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum BodyError {
    /// A pool kind this decoder does not know.
    Kind(String),
    /// A format this decoder does not know, as the body spells it.
    Format(String),
    /// The body is not JSON.
    NotJson,
    /// A field that is missing, of the wrong type or out of range.
    Field(&'static str),
}

impl fmt::Display for BodyError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            BodyError::Kind(kind) => write!(f, "unknown pool kind {kind}"),
            BodyError::Format(format) => write!(f, "unknown {KIND} body format {format}"),
            BodyError::NotJson => f.write_str("the body is not JSON"),
            BodyError::Field(name) => write!(f, "the body's {name} is missing or malformed"),
        }
    }
}

impl error::Error for BodyError {}

/// The whole number `of` holds under `name`, a string of digits.
fn digits<T: FromStr>(of: &Value, name: &'static str) -> Result<T, BodyError> {
    of.get(name)
        .and_then(Value::as_str)
        .and_then(|digits| digits.parse().ok())
        .ok_or(BodyError::Field(name))
}

/// What `of` holds under `name`, `None` for a null; a missing key is refused.
fn optional<'a>(of: &'a Value, name: &'static str) -> Result<Option<&'a Value>, BodyError> {
    match of.get(name) {
        Some(Value::Null) => Ok(None),
        Some(value) => Ok(Some(value)),
        None => Err(BodyError::Field(name)),
    }
}

fn fee_of(body: &Value, name: &'static str) -> Result<Option<TransferFee>, BodyError> {
    optional(body, name)?
        .map(|fee| {
            Ok(TransferFee {
                fee_bps: digits(fee, "fee_bps")?,
                max_fee: digits(fee, "max_fee")?,
            })
        })
        .transpose()
}

fn oracle_of(oracle: &Value) -> Result<OracleFacade, BodyError> {
    let part = |name| oracle.get(name).ok_or(BodyError::Field(name));
    let constants = part("adaptive_fee_constants")?;
    let variables = part("adaptive_fee_variables")?;
    Ok(OracleFacade {
        trade_enable_timestamp: digits(oracle, "trade_enable_timestamp")?,
        adaptive_fee_constants: AdaptiveFeeConstantsFacade {
            filter_period: digits(constants, "filter_period")?,
            decay_period: digits(constants, "decay_period")?,
            reduction_factor: digits(constants, "reduction_factor")?,
            adaptive_fee_control_factor: digits(constants, "adaptive_fee_control_factor")?,
            max_volatility_accumulator: digits(constants, "max_volatility_accumulator")?,
            tick_group_size: digits(constants, "tick_group_size")?,
            major_swap_threshold_ticks: digits(constants, "major_swap_threshold_ticks")?,
        },
        adaptive_fee_variables: AdaptiveFeeVariablesFacade {
            last_reference_update_timestamp: digits(variables, "last_reference_update_timestamp")?,
            last_major_swap_timestamp: digits(variables, "last_major_swap_timestamp")?,
            volatility_reference: digits(variables, "volatility_reference")?,
            tick_group_index_reference: digits(variables, "tick_group_index_reference")?,
            volatility_accumulator: digits(variables, "volatility_accumulator")?,
        },
    })
}

/// A present array's 88 ticks: each listed one initialized with its net
/// liquidity, the rest unused. A tick on no index of the array is refused.
fn ticks_of(
    array: &Value,
    start: i32,
    tick_spacing: u16,
) -> Result<[TickFacade; TICK_ARRAY_SIZE], BodyError> {
    const FIELD: BodyError = BodyError::Field("ticks");
    let mut ticks = [TickFacade::default(); TICK_ARRAY_SIZE];
    for listed in array.get("ticks").and_then(Value::as_array).ok_or(FIELD)? {
        let (index, liquidity_net) = match listed.as_array().map(Vec::as_slice) {
            Some([Value::String(index), Value::String(net)]) => (
                index.parse::<i64>().map_err(|_| FIELD)?,
                net.parse::<i128>().map_err(|_| FIELD)?,
            ),
            _ => return Err(FIELD),
        };
        let (_, tick) = tick_indexes(start, tick_spacing)
            .zip(ticks.iter_mut())
            .find(|(at, _)| *at == index)
            .ok_or(FIELD)?;
        tick.initialized = true;
        tick.liquidity_net = liquidity_net;
    }
    Ok(ticks)
}

fn array_of(array: &Value, tick_spacing: u16) -> Result<HeldArray, BodyError> {
    let start = digits(array, "start")?;
    let state = match array.get("state").and_then(Value::as_str) {
        Some("absent") => ArrayState::Absent,
        Some("pending") => ArrayState::Pending,
        Some("present") => ArrayState::Present(Arc::new(TickArrayFacade {
            start_tick_index: start,
            ticks: ticks_of(array, start, tick_spacing)?,
        })),
        _ => return Err(BodyError::Field("state")),
    };
    Ok(HeldArray { start, state })
}

/// The pool account from its seven stored values, the rest zero.
fn pool_of(pool: &Value) -> Result<Whirlpool, BodyError> {
    let reward = WhirlpoolRewardInfo {
        mint: Pubkey::default(),
        vault: Pubkey::default(),
        extension: [0; 32],
        emissions_per_second_x64: 0,
        growth_global_x64: 0,
    };
    Ok(Whirlpool {
        tick_spacing: digits(pool, "tick_spacing")?,
        fee_tier_index_seed: digits::<u16>(pool, "fee_tier_index_seed")?.to_le_bytes(),
        fee_rate: digits(pool, "fee_rate")?,
        protocol_fee_rate: digits(pool, "protocol_fee_rate")?,
        liquidity: digits(pool, "liquidity")?,
        sqrt_price: digits(pool, "sqrt_price")?,
        tick_current_index: digits(pool, "tick_current_index")?,
        discriminator: [0; 8],
        whirlpools_config: Pubkey::default(),
        whirlpool_bump: [0],
        protocol_fee_owed_a: 0,
        protocol_fee_owed_b: 0,
        token_mint_a: Pubkey::default(),
        token_vault_a: Pubkey::default(),
        fee_growth_global_a: 0,
        token_mint_b: Pubkey::default(),
        token_vault_b: Pubkey::default(),
        fee_growth_global_b: 0,
        reward_last_updated_timestamp: 0,
        reward_infos: [reward.clone(), reward.clone(), reward],
    })
}

/// The copy a stored row holds, which quotes as the one it was sampled from.
/// The transfer fees are the ones stored, not chosen again. The arrays'
/// spacing and the oracle's presence are held to what
/// [`WhirlpoolSnapshot::new`] holds a live copy to.
pub fn decode(row: StoredPool<'_>) -> Result<WhirlpoolSnapshot, BodyError> {
    if row.kind != KIND {
        return Err(BodyError::Kind(row.kind.to_owned()));
    }
    let body: Value = serde_json::from_str(row.body).map_err(|_| BodyError::NotJson)?;
    let format = body.get("format").ok_or(BodyError::Field("format"))?;
    if format.as_u64() != Some(FORMAT) {
        return Err(BodyError::Format(format.to_string()));
    }
    let pool = pool_of(body.get("pool").ok_or(BodyError::Field("pool"))?)?;
    let arrays = body
        .get("arrays")
        .and_then(Value::as_array)
        .ok_or(BodyError::Field("arrays"))?
        .iter()
        .map(|array| array_of(array, pool.tick_spacing))
        .collect::<Result<Vec<_>, _>>()?;
    if !evenly_spaced(arrays.iter(), pool.tick_spacing) {
        return Err(BodyError::Field("arrays"));
    }
    let oracle = optional(&body, "oracle")?.map(oracle_of).transpose()?;
    if oracle.is_some() != has_adaptive_fee(&pool) {
        return Err(BodyError::Field("oracle"));
    }
    Ok(WhirlpoolSnapshot {
        market: row.market,
        version: row.version,
        received: row.received,
        pool: Box::new(pool),
        arrays: arrays.into(),
        oracle,
        transfer_fee_a: fee_of(&body, "transfer_fee_a")?,
        transfer_fee_b: fee_of(&body, "transfer_fee_b")?,
        epoch: digits(&body, "epoch")?,
        base_is_a: body
            .get("base_is_a")
            .and_then(Value::as_bool)
            .ok_or(BodyError::Field("base_is_a"))?,
        base_decimals: row.base_decimals,
        quote_decimals: row.quote_decimals,
        chain_time: body
            .get("chain_time")
            .and_then(Value::as_i64)
            .ok_or(BodyError::Field("chain_time"))?,
        chain_time_read: body
            .get("chain_time_read")
            .and_then(Value::as_u64)
            .map(UnixMicros)
            .ok_or(BodyError::Field("chain_time_read"))?,
    })
}

#[cfg(test)]
pub(crate) mod tests;
