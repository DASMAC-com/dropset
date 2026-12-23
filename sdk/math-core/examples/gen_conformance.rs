//! Generate the cross-language Price conformance vectors.
//!
//! `cargo run -p dropset-math-core --example gen_conformance` prints the
//! canonical JSON to stdout (or, with `--write`, writes it back to the
//! checked-in path — see `make conformance-vectors`); it is checked in at
//! `sdk/conformance/price_vectors.json` and verified in both Rust
//! (`tests/conformance.rs`) and TS (`sdk/ts/src/conformance.test.ts`).
//!
//! Scope (interface/sdk.md § SDK): the `Price` math. `simulate_swap`
//! conformance (which needs serialized market fixtures) is a follow-up.

use dropset_math_core::matching_math::flip_level_price;
use dropset_math_core::price::Price;
use serde_json::{json, Value};

fn decode_case(p: Price) -> Value {
    json!({ "bits": p.as_u32(), "value": p.to_f64(), "valid": p.is_valid() })
}

fn main() {
    // Regular prices spanning exponents + both sentinels.
    let prices = [
        Price::encode(10_000_000, 0).unwrap(),  // 1.0
        Price::encode(10_850_000, 0).unwrap(),  // 1.085 (EUR/USD)
        Price::encode(99_000_000, -1).unwrap(), // 0.99
        Price::encode(98_700_000, 2).unwrap(),  // 987.0
        Price::encode(10_000_000, -2).unwrap(), // 0.01
        Price::ZERO,
        Price::INFINITY,
    ];
    let decode: Vec<Value> = prices.iter().map(|p| decode_case(*p)).collect();

    // value -> bits (None serializes as null). `1e12` is far above the FX
    // band but still fits the `u64` scaling intermediate, so it pins the
    // accept side of the reject boundary (it must NOT be rejected).
    let encode_values = [0.0_f64, 1.0, 1.085, 0.99, 987.0, 0.01, 1e12];
    let encode: Vec<Value> = encode_values
        .iter()
        .map(|&v| json!({ "value": v, "bits": Price::from_value(v).map(|p| p.as_u32()) }))
        .collect();

    // Reject-path: inputs both forks must reject — `Price::from_value`
    // returns `None`, TS `encodePrice` throws `RangeError`. The contract is
    // non-finite and negative input, plus any finite value so large that
    // `value * 1e7` overflows `u64` (e.g. `1e300`, `1e13`): both forks now
    // reject these rather than Rust silently saturating the `f64`->`u64`
    // cast to a bogus finite `Price`. serde can't emit NaN/±inf as JSON
    // numbers, so they ride as string tags the replays map back (`"nan"`,
    // `"inf"`, `"-inf"`); finite huge values stay JSON numbers. `bits` is
    // always null (the reject marker).
    let encode_reject = json!([
        { "value": -1.0, "bits": Value::Null },
        { "value": "nan", "bits": Value::Null },
        { "value": "inf", "bits": Value::Null },
        { "value": "-inf", "bits": Value::Null },
        { "value": 1e13, "bits": Value::Null },
        { "value": 1e300, "bits": Value::Null },
    ]);

    // Ratio math (saturated to u64 for the JS/wasm boundary).
    //
    // The spread is the same price x amount cross-product
    // `roundtrip_never_overcharges_taker` pins in-crate, so the TS fork —
    // which has no property test of its own — inherits the same rounding
    // coverage. Both decoders truncate toward zero, and most of these
    // combinations divide inexactly, so a fork that ceil'd or rounded
    // half-up disagrees here instead of passing a suite of exact
    // divisions. The minimal discriminating pairs are `quote_for_base` at
    // 1.085 with base 3, which must give 3 rather than 4, and
    // `base_for_quote` at 1.085 with quote 1, which must give 0 rather
    // than 1.
    let ratio_prices = [
        Price::encode(10_000_000, 0).unwrap(),  // 1.0
        Price::encode(10_850_000, 0).unwrap(),  // 1.085 (EUR/USD)
        Price::encode(33_333_333, 0).unwrap(),  // ~3.333, never exact
        Price::encode(98_700_000, 2).unwrap(),  // 987
        Price::encode(10_000_000, -2).unwrap(), // 0.01
        Price::encode(99_999_999, 5).unwrap(),  // 999_999.99
    ];
    // Every price and amount the six replaced cases used is present in the
    // two axes — 1_000_000 and 1_000 for `quote_for_base`, 1_000_000 and
    // 1_085_000 for `base_for_quote` — so the cross-product is a strict
    // superset and the change only adds coverage.
    //
    // Keep both axes small enough that no product exceeds 2^53: `expected`
    // rides as a JSON number and the TS fork widens it with `BigInt`, which
    // is lossless only below that. The current maximum is 7_777_777_699_222_222.
    // A larger price or amount would break the round-trip loudly (TS computes
    // its own value and would mismatch) but for a reason that reads as
    // nothing to do with the addition.
    let ratio_amounts = [
        1_u64,
        3,
        7,
        999,
        1_000,
        1_000_000,
        1_085_000,
        1_085_321,
        7_777_777_777,
    ];

    let quote_for_base: Vec<Value> = ratio_prices
        .iter()
        .flat_map(|&p| {
            ratio_amounts.iter().map(move |&base| {
                json!({ "bits": p.as_u32(), "base": base,
                        "expected": p.quote_for_base(base).min(u64::MAX as u128) as u64 })
            })
        })
        .collect();

    let base_for_quote: Vec<Value> = ratio_prices
        .iter()
        .flat_map(|&p| {
            ratio_amounts.iter().map(move |&quote| {
                json!({ "bits": p.as_u32(), "quote": quote,
                        "expected": p.base_for_quote(quote).min(u64::MAX as u128) as u64 })
            })
        })
        .collect();

    // The saturating regime the clamped cases above cannot reach: the
    // smallest exponent over the largest quote scales the numerator past
    // `u128::MAX`, where Rust's `saturating_mul` clamps per decade. Stored
    // without the `u64` clamp, so the `u128` saturation is what this pins,
    // and as decimal strings, since neither amount survives a JSON number
    // into TS.
    let tiny = Price::encode(10_000_000, -16).unwrap(); // biased exponent 0
    let base_for_quote_saturating = json!([{
        "bits": tiny.as_u32(),
        "quote": u64::MAX.to_string(),
        "expected": tiny.base_for_quote(u64::MAX).to_string(),
    }]);

    // Flip pricing: the price a filled level's proceeds rest at, `price ×
    // (PPM ∓ spread) / PPM` in decoded space (asks minus, bids plus),
    // re-encoded. A zero spread is the unmatchable `ZERO` sentinel rather
    // than the identity, so the zero rows pin that a non-flipping level
    // never rests a same-price reverse order; an ask spread of a whole PPM
    // or more prices to nothing and falls to the same sentinel.
    let flip_prices = [
        Price::encode(10_904_000, 0).unwrap(),  // 1.0904
        Price::encode(33_333_333, 0).unwrap(),  // ~3.333, never exact
        Price::encode(10_000_000, -2).unwrap(), // 0.01
    ];
    let flip_spreads = [0_u32, 1, 1_000, 2_500, 999_999, 1_000_000, u32::MAX];
    let flip_level_price_rows: Vec<Value> = flip_prices
        .iter()
        .flat_map(|&p| {
            flip_spreads.iter().flat_map(move |&spread| {
                [true, false].map(move |is_ask| {
                    json!({ "bits": p.as_u32(), "spread_ppm": spread, "is_ask": is_ask,
                            "expected": flip_level_price(p, spread, is_ask).as_u32() })
                })
            })
        })
        .collect();

    let doc = json!({
        "_comment": "Generated by `cargo run -p dropset-math-core --example gen_conformance`. Do not edit by hand. Verified in Rust (sdk/math-core/tests/conformance.rs) and TS (sdk/ts/src/conformance.test.ts); `flip_level_price` (a filled level's reverse-order price, `ZERO` at a zero spread) is Rust-only, replayed by the math-core and program suites (the program's flush materializing it is pinned by its own accrual tests). Integer fields are exact; the float `value` is display-only and compared with a small relative tolerance (cross-language pow differs by ULPs); `value: null` is the INFINITY sentinel. `encode_reject` inputs must reject on both forks (Rust None / TS RangeError); non-finite values ride as string tags (\"nan\"/\"inf\"/\"-inf\").",
        "decode": decode,
        "encode": encode,
        "encode_reject": encode_reject,
        "quote_for_base": quote_for_base,
        "base_for_quote": base_for_quote,
        "base_for_quote_saturating": base_for_quote_saturating,
        "flip_level_price": flip_level_price_rows,
    });
    emit(&doc, "price_vectors.json");
}

/// Print the canonical pretty JSON to stdout, or — with `--write` — write
/// it to the checked-in `sdk/conformance/<file>` so `make
/// conformance-vectors` can regenerate the vectors without a shell
/// redirect. The trailing newline matches `println!` either way, so the
/// CI freshness gate sees identical bytes.
fn emit(doc: &Value, file: &str) {
    let json = serde_json::to_string_pretty(doc).unwrap();
    if std::env::args().any(|a| a == "--write") {
        let dir = concat!(env!("CARGO_MANIFEST_DIR"), "/../conformance/");
        std::fs::write(format!("{dir}{file}"), format!("{json}\n")).unwrap();
    } else {
        println!("{json}");
    }
}
