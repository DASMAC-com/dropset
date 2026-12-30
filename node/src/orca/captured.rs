//! The captured pools under `node/tests/fixtures/orca/`, and the test the
//! quote is trusted on: on each pool's captured accounts, the quote must
//! equal, to the unit, every swap the chain simulated on those same
//! accounts. `dropset-node capture-fixture` writes them.

use std::path::{Path, PathBuf};
use std::str::FromStr;
use std::sync::Arc;

use borsh::BorshDeserialize;
use orca_whirlpools_client::{Traded, Whirlpool};
use orca_whirlpools_core::OracleFacade;
use serde_json::Value;
use solana_pubkey::Pubkey;

use super::accounts;
use super::arrays::{shifted, ArrayState, HeldArray, HeldSet};
use super::chain;
use super::snapshot::quote::PAST_REACH;
use super::snapshot::{fee_in, ArrayPart, MintPart, WhirlpoolParts, WhirlpoolSnapshot};
use super::OUT_OF_ARRAYS;
use crate::model::{
    Amount, ChainCosts, CostState, Costs, Mark, MarketId, QuoteError, QuoteRequest, Side,
    Specified, StateVersion, UnixMicros,
};

/// The fixtures the set must hold, by directory.
const NAMES: [&str; 6] = [
    "adaptive-fee",
    "dynamic-array",
    "eurc-usdc",
    "shifted",
    "tgbp-usdc",
    "transfer-fee",
];

/// The tag a dynamic tick array's account opens with.
const DYNAMIC: [u8; 8] = orca_whirlpools_client::DYNAMIC_TICK_ARRAY_DISCRIMINATOR;

/// One simulated swap.
pub struct Swap {
    pub a_to_b: bool,
    pub exact_in: bool,
    pub amount: u64,
    /// The chain's time when it ran, in seconds.
    pub chain_time: u64,
    /// The chain's amounts in and out, or its error code.
    pub answer: Result<(u64, u64), u64>,
    /// The pool's tick after it, and the initialized ticks it crossed; both
    /// absent for a refusal.
    pub end_tick: Option<i32>,
    pub crossed: Option<u64>,
    /// The `Traded` event's bytes, its tag included; empty for a refusal.
    pub event: Vec<u8>,
}

/// One capture, decoded.
pub struct Captured {
    pub name: String,
    pub address: Pubkey,
    pub pool: Whirlpool,
    pub arrays: Vec<ArrayPart>,
    /// The starts of the arrays with the dynamic layout.
    pub dynamic: Vec<i32>,
    pub oracle: Option<OracleFacade>,
    pub mint_a: MintPart,
    pub mint_b: MintPart,
    pub clock: chain::ChainClock,
    pub swaps: Vec<Swap>,
}

fn directory(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/orca")
        .join(name)
}

fn key(value: &Value) -> Pubkey {
    Pubkey::from_str(value.as_str().expect("an address")).expect("a Solana address")
}

/// An amount, which a fixture spells as digits.
fn digits(value: &Value) -> u64 {
    value.as_str().expect("digits").parse().expect("an amount")
}

fn swap(row: &Value) -> Swap {
    use base64::Engine;
    let filled = row["error"].is_null();
    Swap {
        a_to_b: row["a_to_b"].as_bool().expect("a direction"),
        exact_in: match row["mode"].as_str() {
            Some("exact_in") => true,
            Some("exact_out") => false,
            other => panic!("a mode, not {other:?}"),
        },
        amount: digits(&row["amount"]),
        chain_time: row["chain_time"].as_u64().expect("a time"),
        answer: if filled {
            Ok((digits(&row["amount_in"]), digits(&row["amount_out"])))
        } else {
            Err(row["error"].as_u64().expect("an error code"))
        },
        end_tick: row["end_tick"]
            .as_i64()
            .map(|tick| i32::try_from(tick).unwrap()),
        crossed: row["ticks_crossed"].as_u64(),
        event: base64::engine::general_purpose::STANDARD
            .decode(row["event"].as_str().unwrap_or_default())
            .expect("base64"),
    }
}

/// The capture in the directory `name`.
pub fn load(name: &str) -> Captured {
    let at = directory(name);
    let read = |file: &str| {
        std::fs::read(at.join(file)).unwrap_or_else(|error| panic!("{name}/{file}: {error}"))
    };
    let capture: Value = serde_json::from_slice(&read("capture.json")).expect("JSON");
    let mut dynamic = Vec::new();
    let arrays = capture["arrays"]
        .as_array()
        .expect("arrays")
        .iter()
        .map(|array| {
            let start = i32::try_from(array["start"].as_i64().expect("a start")).unwrap();
            let (state, pool) = match array["state"].as_str() {
                Some("present") => {
                    let bytes = read(&format!("array_{start}.bin"));
                    if bytes.starts_with(&DYNAMIC) {
                        dynamic.push(start);
                    }
                    let account = accounts::tick_array(&bytes).expect("a tick array");
                    (
                        ArrayState::Present(Arc::new(account.array)),
                        Some(account.pool),
                    )
                }
                Some("absent") => (ArrayState::Absent, None),
                other => panic!("a state, not {other:?}"),
            };
            ArrayPart {
                held: HeldArray { start, state },
                pool,
            }
        })
        .collect();
    let mint = |side: &str| MintPart {
        address: key(&capture[side]["address"]),
        account: chain::mint(
            &key(&capture[side]["program"]),
            &read(&format!("{side}.bin")),
        )
        .expect("a mint"),
    };
    Captured {
        name: name.to_owned(),
        address: key(&capture["pool"]),
        pool: accounts::pool(&read("pool.bin")).expect("a pool"),
        arrays,
        dynamic,
        oracle: capture["oracle"]
            .as_str()
            .map(|_| accounts::oracle(&read("oracle.bin")).expect("an oracle"))
            .map(|account| account.oracle),
        mint_a: mint("mint_a"),
        mint_b: mint("mint_b"),
        clock: chain::clock(&read("clock.bin")).expect("a clock"),
        swaps: capture["swaps"]
            .as_array()
            .expect("swaps")
            .iter()
            .map(swap)
            .collect(),
    }
}

/// Every capture in the set.
pub fn all() -> Vec<Captured> {
    NAMES.into_iter().map(load).collect()
}

fn market() -> MarketId {
    MarketId::parse("orca:BASE-QUOTE").unwrap()
}

impl Captured {
    /// The copy the captured accounts make, with the base as token A or B.
    pub fn snapshot(&self, base_is_a: bool) -> WhirlpoolSnapshot {
        let (base, quote) = if base_is_a {
            (self.mint_a, self.mint_b)
        } else {
            (self.mint_b, self.mint_a)
        };
        WhirlpoolSnapshot::new(WhirlpoolParts {
            market: market(),
            version: StateVersion {
                generation: 0,
                count: 1,
                mark: Mark::Slot(self.clock.slot),
            },
            received: UnixMicros(0),
            address: self.address,
            pool: self.pool.clone(),
            arrays: self.arrays.clone(),
            oracle: self.oracle,
            base,
            quote,
            clock: self.clock,
            clock_read: UnixMicros(0),
        })
        .unwrap_or_else(|error| panic!("{}: {error}", self.name))
    }

    /// The swaps of one direction and mode the chain filled.
    fn filled(&self, a_to_b: bool, exact_in: bool) -> impl Iterator<Item = &Swap> {
        self.swaps.iter().filter(move |swap| {
            swap.a_to_b == a_to_b && swap.exact_in == exact_in && swap.answer.is_ok()
        })
    }
}

impl Swap {
    /// The request that asks this swap of a pool with the base as token A
    /// or B.
    pub fn request(&self, base_is_a: bool) -> QuoteRequest {
        let amount = Amount(self.amount.into());
        QuoteRequest {
            side: if self.a_to_b == base_is_a {
                Side::SellBase
            } else {
                Side::BuyBase
            },
            amount: if self.exact_in {
                Specified::ExactIn(amount)
            } else {
                Specified::ExactOut(amount)
            },
            now: UnixMicros(0),
        }
    }
}

/// The trust: the chain's own answer, or its refusal, for every swap.
#[test]
fn every_quote_equals_the_chains_swap_to_the_unit() {
    let chain = ChainCosts::default().with([(market(), Costs::NONE)]);
    let costs = CostState::new(Arc::default(), Arc::new(chain));
    let mut wrong = Vec::new();
    for captured in all() {
        for base_is_a in [true, false] {
            let copy = captured.snapshot(base_is_a);
            for swap in &captured.swaps {
                let quote = copy.quote_at(&swap.request(base_is_a), &costs, swap.chain_time);
                let same = match (&quote, swap.answer) {
                    (Ok(quote), Ok((amount_in, amount_out))) => {
                        (quote.amount_in, quote.amount_out)
                            == (Amount(amount_in.into()), Amount(amount_out.into()))
                    }
                    (Err(QuoteError::Unsupported(PAST_REACH)), Err(code)) => code == OUT_OF_ARRAYS,
                    _ => false,
                };
                if !same {
                    let quote = quote.map(|quote| (quote.amount_in, quote.amount_out));
                    wrong.push(format!(
                        "{} base_is_a={base_is_a} a_to_b={} exact_in={} {}: chain {:?}, quote {quote:?}",
                        captured.name, swap.a_to_b, swap.exact_in, swap.amount, swap.answer
                    ));
                }
            }
        }
    }
    assert!(wrong.is_empty(), "{}", wrong.join("\n"));
}

#[test]
fn every_capture_has_the_sizes_the_test_needs() {
    for captured in all() {
        for a_to_b in [true, false] {
            let what = format!("{} a_to_b={a_to_b}", captured.name);
            assert!(captured.filled(a_to_b, true).count() >= 12, "{what}");
            assert!(captured.filled(a_to_b, false).count() >= 4, "{what}");
            let refused = captured
                .swaps
                .iter()
                .any(|swap| swap.a_to_b == a_to_b && swap.answer == Err(OUT_OF_ARRAYS));
            assert!(refused, "{what}: none past the reach");
        }
    }
}

/// The two followed pools, EURC/USDC and TGBP/USDC, are swapped across no
/// tick and one, each way, and EURC/USDC across several. TGBP/USDC has only
/// one initialized tick within the program's reach on either side. The other
/// pools are held to their own case instead, whatever ticks they have.
#[test]
fn the_listed_pools_cross_no_tick_one_and_several() {
    for (name, most) in [("eurc-usdc", 2..), ("tgbp-usdc", 1..)] {
        let captured = load(name);
        for a_to_b in [true, false] {
            let crossed: Vec<u64> = captured
                .filled(a_to_b, true)
                .filter_map(|swap| swap.crossed)
                .collect();
            let what = format!("{name} a_to_b={a_to_b}: {crossed:?}");
            assert!(crossed.contains(&0) && crossed.contains(&1), "{what}");
            assert!(
                crossed.iter().any(|crossed| most.contains(crossed)),
                "{what}"
            );
        }
    }
}

/// What a `Traded` event states, transfer fees included: its input is what
/// left the wallet and its output what left the pool, each before the
/// mint's transfer fee, which stands beside it. So the wallet receives the
/// output less its fee.
#[test]
fn a_traded_event_states_its_amounts_before_transfer_fees() {
    let mut taxed = [false; 2];
    for captured in all() {
        for swap in &captured.swaps {
            let Ok((amount_in, amount_out)) = swap.answer else {
                continue;
            };
            let what = format!("{} {} {}", captured.name, swap.a_to_b, swap.amount);
            let traded = Traded::try_from_slice(&swap.event[8..]).expect("a Traded event");
            assert_eq!(traded.whirlpool, captured.address, "{what}");
            assert_eq!(traded.a_to_b, swap.a_to_b, "{what}");
            assert_eq!(traded.pre_sqrt_price, captured.pool.sqrt_price, "{what}");
            assert_eq!(traded.input_amount, amount_in, "{what}: in");
            let arrived = traded.output_amount - traded.output_transfer_fee;
            assert_eq!(arrived, amount_out, "{what}: out");
            taxed[0] |= traded.input_transfer_fee > 0;
            taxed[1] |= traded.output_transfer_fee > 0;
        }
    }
    assert_eq!(taxed, [true; 2], "a fee was taken on each side");
}

/// Each case a plain pool does not reach is held by the fixture named for
/// it, so a capture taken again without the case fails here.
#[test]
fn each_special_case_is_in_its_fixture() {
    let adaptive = load("adaptive-fee");
    let oracle = adaptive.oracle.expect("an oracle");
    assert!(oracle.adaptive_fee_constants.adaptive_fee_control_factor > 0);
    let group = i32::from(oracle.adaptive_fee_constants.tick_group_size);
    let start = adaptive.pool.tick_current_index.div_euclid(group);
    for a_to_b in [true, false] {
        let groups = adaptive
            .filled(a_to_b, true)
            .filter_map(|swap| swap.end_tick)
            .map(|end| end.div_euclid(group).abs_diff(start));
        assert!(groups.max() > Some(1), "swaps cross tick groups");
    }

    let taxed = load("transfer-fee");
    let fee = |mint: MintPart| fee_in(mint.account.transfer_fee, taxed.clock.epoch);
    let fees = [fee(taxed.mint_a), fee(taxed.mint_b)];
    assert!(fees.into_iter().flatten().any(|fee| fee.fee_bps > 0));

    let dynamic = load("dynamic-array");
    let width = i32::from(dynamic.pool.tick_spacing) * 88;
    for a_to_b in [true, false] {
        // Across initialized ticks, to an end inside a dynamic array.
        let read = dynamic.filled(a_to_b, true).any(|swap| {
            let end = swap.end_tick.unwrap().div_euclid(width) * width;
            swap.crossed > Some(0) && dynamic.dynamic.contains(&end)
        });
        assert!(read, "a swap uses a dynamic array, a_to_b={a_to_b}");
    }

    let at_end = load("shifted");
    let (tick, spacing) = (at_end.pool.tick_current_index, at_end.pool.tick_spacing);
    assert_eq!(shifted(tick, spacing), Some(true));
    // Only the shifted walk reaches the third array above the current one,
    // so a swap that ends there is what tells the two walks apart.
    let third = at_end.arrays.last().unwrap().held.start;
    let reached = at_end
        .filled(false, true)
        .any(|swap| swap.end_tick >= Some(third));
    assert!(reached, "a B to A swap ends in the third array above");
}

/// The captured arrays are the ones the node would hold for that pool.
#[test]
fn a_capture_holds_the_six_arrays_the_node_would() {
    for captured in all() {
        let pool = &captured.pool;
        let held = HeldSet::new(pool.tick_current_index, pool.tick_spacing).unwrap();
        let held: Vec<i32> = held.arrays().iter().map(|array| array.start).collect();
        let starts: Vec<i32> = captured.arrays.iter().map(|part| part.held.start).collect();
        assert_eq!(starts, held, "{}", captured.name);
    }
}
