use super::super::tests::build;
use super::*;
use crate::orca::chain::{FeeStep, MintFees};

/// A body of format 1, kept as it was first written. When the encoding
/// changes, `FORMAT` rises and a new file is kept beside this one, which
/// stays as it is.
pub(crate) const KEPT_BODY: &str = include_str!("whirlpool_format_1.json");

/// The copy `KEPT_BODY` holds: every array state, an oracle, one transfer
/// fee, and values past what a JSON number carries.
pub(crate) fn kept_copy() -> WhirlpoolSnapshot {
    build(|parts| {
        parts.pool.fee_tier_index_seed = 1_024u16.to_le_bytes();
        parts.pool.liquidity = u128::MAX;
        parts.pool.sqrt_price = (1 << 64) + 1;
        for (array, tick, net) in [
            (0, 0, 9_007_199_254_740_993),
            (2, 1, i128::MIN),
            (2, 87, i128::MAX),
        ] {
            let ArrayState::Present(array) = &mut parts.arrays[array].held.state else {
                panic!("a present array");
            };
            let tick = &mut Arc::make_mut(array).ticks[tick];
            tick.initialized = true;
            tick.liquidity_net = net;
        }
        parts.oracle = Some(OracleFacade {
            trade_enable_timestamp: u64::MAX,
            adaptive_fee_constants: AdaptiveFeeConstantsFacade {
                filter_period: 30,
                decay_period: 600,
                reduction_factor: 500,
                adaptive_fee_control_factor: 5_000,
                max_volatility_accumulator: 350_000,
                tick_group_size: 32,
                major_swap_threshold_ticks: 16,
            },
            adaptive_fee_variables: AdaptiveFeeVariablesFacade {
                last_reference_update_timestamp: 1_700_000_001,
                last_major_swap_timestamp: 1_700_000_002,
                volatility_reference: 10_000,
                tick_group_index_reference: -3,
                volatility_accumulator: 20_000,
            },
        });
        let step = |epoch, rate_bps, cap| FeeStep {
            epoch,
            rate_bps,
            cap,
        };
        // The base is token B; the newer fee is in force from epoch 700.
        parts.base.account.transfer_fee = Some(MintFees {
            older: step(600, 100, 5_000),
            newer: step(700, 250, u64::MAX),
        });
    })
    .unwrap()
}

/// A row of `kept_copy`'s columns holding `kind` and `body`.
fn row<'a>(kind: &'a str, body: &'a str) -> StoredPool<'a> {
    let copy = kept_copy();
    StoredPool {
        market: copy.market.clone(),
        version: copy.version,
        received: copy.received,
        base_decimals: copy.base_decimals,
        quote_decimals: copy.quote_decimals,
        kind,
        body,
    }
}

fn json(text: &str) -> Value {
    serde_json::from_str(text).unwrap()
}

/// The refusal of the kept body with `change` made to it.
fn refusal(change: impl FnOnce(&mut Value)) -> BodyError {
    let mut body = json(KEPT_BODY);
    change(&mut body);
    decode(row(KIND, &body.to_string())).unwrap_err()
}

#[test]
fn the_kept_body_is_what_format_1_encodes() {
    assert_eq!(json(&encode(&kept_copy())), json(KEPT_BODY));
}

#[test]
fn the_kept_body_decodes_to_its_copy() {
    let want = kept_copy();
    let got = decode(row(KIND, KEPT_BODY)).unwrap();
    assert_eq!(got.market, want.market);
    assert_eq!(got.version, want.version);
    assert_eq!(got.received, want.received);
    assert_eq!(got.arrays, want.arrays);
    assert_eq!(got.oracle, want.oracle);
    assert_eq!(got.transfer_fee_a, None);
    assert_eq!(got.transfer_fee_b, want.transfer_fee_b);
    assert_eq!(got.epoch, want.epoch);
    assert_eq!(got.base_is_a, want.base_is_a);
    assert_eq!(
        (got.base_decimals, got.quote_decimals),
        (want.base_decimals, want.quote_decimals)
    );
    assert_eq!(got.chain_time, want.chain_time);
    assert_eq!(got.chain_time_read, want.chain_time_read);
    // The seven values kept of the pool account, and one left out.
    let kept = |pool: &Whirlpool| {
        (
            pool.tick_spacing,
            pool.fee_tier_index_seed,
            pool.fee_rate,
            pool.protocol_fee_rate,
            pool.liquidity,
            pool.sqrt_price,
            pool.tick_current_index,
        )
    };
    assert_eq!(kept(&got.pool), kept(&want.pool));
    assert_eq!(got.pool.token_mint_a, Pubkey::default());
}

#[test]
fn an_unknown_kind_or_format_refuses_its_row_by_name_and_no_other() {
    let later = KEPT_BODY.replace("\"format\": 1", "\"format\": 2");
    let rows = [
        row("curve", KEPT_BODY),
        row(KIND, &later),
        row(KIND, KEPT_BODY),
    ];
    let read: Vec<Result<(), String>> = rows
        .into_iter()
        .map(|row| decode(row).map(|_| ()).map_err(|error| error.to_string()))
        .collect();
    assert_eq!(
        read,
        [
            Err("unknown pool kind curve".to_owned()),
            Err("unknown whirlpool body format 2".to_owned()),
            Ok(()),
        ]
    );
}

#[test]
fn a_malformed_body_is_refused_naming_the_field() {
    assert_eq!(
        decode(row(KIND, "{")).unwrap_err(),
        BodyError::NotJson,
        "cut short"
    );
    let field = BodyError::Field;
    assert_eq!(refusal(|b| b["epoch"] = json!(700)), field("epoch"));
    assert_eq!(
        refusal(|b| b["pool"]["fee_rate"] = json!("65536")),
        field("fee_rate")
    );
    assert_eq!(
        refusal(|b| b["arrays"][1]["state"] = json!("gone")),
        field("state")
    );
    // Tick 65 is on no index of an array spaced by 64.
    assert_eq!(
        refusal(|b| b["arrays"][2]["ticks"][0][0] = json!("65")),
        field("ticks")
    );
    // The array's second tick listed as its first again.
    assert_eq!(
        refusal(|b| b["arrays"][2]["ticks"][1][0] = json!("64")),
        field("ticks")
    );
    assert_eq!(
        refusal(|b| b["arrays"][1]["start"] = json!("-5631")),
        field("arrays")
    );
    assert_eq!(refusal(|b| b["oracle"] = Value::Null), field("oracle"));
    let missing = refusal(|b| {
        b.as_object_mut().unwrap().remove("transfer_fee_a");
    });
    assert_eq!(missing, field("transfer_fee_a"));
}
