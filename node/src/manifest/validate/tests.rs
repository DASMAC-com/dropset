// cspell:word newdex
// cspell:word newkind

#![allow(
    clippy::indexing_slicing,
    clippy::unwrap_used,
    reason = "a test panics to fail"
)]

use super::cases::{
    fee, fixture, market, market_mut, move_pool, other_cases, rule, token, v1_cases, venue, Case,
    V4_POOL,
};
use super::*;

fn lines(rows: &ManifestRows) -> Vec<String> {
    every_row(rows).iter().map(ToString::to_string).collect()
}

fn broken(change: fn(&mut ManifestRows)) -> ManifestRows {
    let mut rows = fixture();
    change(&mut rows);
    rows
}

#[test]
fn the_fixture_breaks_no_rule() {
    assert_eq!(lines(&fixture()), Vec::<String>::new());
}

#[test]
fn each_case_gives_exactly_its_line() {
    let v1 = v1_cases().into_iter().map(|case| case.case);
    for Case { line, change } in v1.chain(other_cases()) {
        assert_eq!(lines(&broken(change)), [line], "{line}");
    }
}

#[test]
fn every_v1_text_has_a_case() {
    // One case per row of the design's V1 table, the two decimals ranges
    // and the two references of a market's base and quote each counted.
    assert_eq!(v1_cases().len(), 50);
}

#[test]
fn a_violation_prints_as_one_line() {
    let violation = Violation {
        rule: Rule::V12,
        table: Table::Market,
        key: "aerodrome-base:0xab".to_owned(),
        what: "a pool market states decimals".to_owned(),
    };
    assert_eq!(
        violation.to_string(),
        "error: V12: market aerodrome-base:0xab: a pool market states decimals"
    );
}

#[test]
fn rules_sort_in_number_order() {
    let all = [
        Rule::V1,
        Rule::V2,
        Rule::V5,
        Rule::V7,
        Rule::V8,
        Rule::V9,
        Rule::V10,
        Rule::V11,
        Rule::V12,
        Rule::V13,
        Rule::V14,
        Rule::V15,
        Rule::V16,
        Rule::V24,
        Rule::V25,
    ];
    let mut sorted = all;
    sorted.sort();
    assert_eq!(sorted, all);
    let ids: Vec<u32> = all
        .iter()
        .map(|rule| rule.as_str()[1..].parse().unwrap())
        .collect();
    assert!(ids.windows(2).all(|pair| pair[0] < pair[1]), "{ids:?}");
}

#[test]
fn v2_is_skipped_where_the_kind_or_exchange_is_unknown() {
    // A chain of a kind this binary does not know: no address on it is
    // judged, a token's, a market's or a contract's.
    let mut rows = fixture();
    rows.chains[0].kind = "newkind".to_owned();
    rows.tokens[0].address = format!("{}00", rows.tokens[0].address);
    rows.venues[2]
        .contracts
        .insert("router".to_owned(), "nothing".repeat(5));
    move_pool(&mut rows, V4_POOL);
    assert_eq!(lines(&rows), Vec::<String>::new());

    // A market whose venue's exchange is not one this binary knows.
    let mut rows = fixture();
    rows.venues.push(venue("newdex", Some("base")));
    rows.markets.push(market(
        "newdex-base",
        "EURC",
        "USDC",
        Some(&"ab".repeat(32)),
    ));
    assert_eq!(lines(&rows), Vec::<String>::new());
}

#[test]
fn violations_sort_by_table_then_key_then_rule() {
    let mut rows = fixture();
    // A retention rule, a fee and two tokens, each with a mistake, the
    // second token with two: listed out of order.
    rows.retention.push(rule(Some("nowhere"), 3, "all", None));
    rows.fees.push(fee("kraken", None, -1));
    rows.tokens.push(token(
        "ZZZ",
        "base",
        "0x3333333333333333333333333333333333333333",
    ));
    let mut both = token("SOL", "nowhere", "short");
    both.decimals = 40;
    rows.tokens.push(both);
    let expected = [
        "error: V1: token SOL@nowhere: decimals is not 0 to 36",
        "error: V1: token SOL@nowhere: nowhere is not a chain",
        "error: V1: token SOL@nowhere: the address is not 32 to 66 letters and digits",
        "error: V1: token ZZZ@base: ZZZ is not an asset",
        "error: V1: fee kraken: a second fee row for the same scope",
        "error: V1: fee kraken: taker_ppb is not 0 to 1000000000",
        "error: V1: retention nowhere/3: nowhere is not a venue",
    ];
    assert_eq!(lines(&rows), expected);
    // Any order of the rows gives the same lines.
    rows.tokens.reverse();
    rows.fees.reverse();
    rows.retention.reverse();
    rows.retention.rotate_left(2);
    assert_eq!(lines(&rows), expected);

    // Within one key, by rule number: a V1 before a V7.
    let mut rows = fixture();
    rows.retention
        .push(rule(Some("aerodrome-base"), 0, "Odd", None));
    rows.retention
        .push(rule(Some("aerodrome-base"), 0, "odd", None));
    assert_eq!(
        lines(&rows),
        [
            "error: V1: retention aerodrome-base/0: a second rule for the same age",
            "error: V1: retention aerodrome-base/0: keep is not a lower-case word of 1 to 20",
            "error: V7: retention aerodrome-base/0: keep odd is not a word this binary knows",
            "error: V7: retention aerodrome-base/0: the venue has a chain",
        ]
    );
}

#[test]
fn one_mistake_gives_one_line() {
    // A market whose id is malformed is reported for the id alone, and a
    // fee row naming it for the reference alone.
    let mut rows = fixture();
    let exchange = market_mut(&mut rows, "kraken:ETH-USD");
    exchange.id = "kraken:ETH_USD".to_owned();
    rows.fees[1].market = Some("kraken:ETH_USD".to_owned());
    assert_eq!(
        lines(&rows),
        [
            "error: V1: market kraken:ETH_USD: the id is not its venue and pair, or address",
            "error: V1: fee kraken:ETH_USD: kraken:ETH_USD is not a market",
        ]
    );

    // A malformed address is judged by its shape, never also by V2.
    let rows = broken(|r| r.tokens[0].address = "0x83".to_owned());
    assert_eq!(lines(&rows).len(), 1);

    // A fee row naming no venue is not also judged against that venue.
    let rows = broken(|r| r.fees.push(fee("nowhere", Some("kraken:ETH-USD"), 0)));
    assert_eq!(
        lines(&rows),
        ["error: V1: fee kraken:ETH-USD: nowhere is not a venue"]
    );

    // An interval that is not above zero is not also an interval set.
    let rows = broken(|r| r.retention[0].cuts_every_secs = Some(0));
    assert_eq!(
        lines(&rows),
        ["error: V1: retention */0: cuts_every_secs is not above zero"]
    );
}

/// The V8 lines for a ladder of `(after_days, keep, cuts_every_secs)`
/// rules with no venue.
fn ladder(rules: &[(i32, &str, Option<i32>)]) -> Vec<String> {
    let mut rows = fixture();
    rows.retention = rules
        .iter()
        .map(|&(days, keep, every)| rule(None, days, keep, every))
        .collect();
    lines(&rows)
}

#[test]
fn v8_equal_neighbors_and_each_step_pass() {
    let steps = [
        (0, "all", None),
        (1, "all", None),
        (2, "cuts", None),
        (3, "cuts", None),
        (4, "cuts", Some(60)),
        (5, "cuts", Some(60)),
        (6, "cuts", Some(3_600)),
        (7, "none", None),
        (8, "none", None),
    ];
    assert_eq!(ladder(&steps), Vec::<String>::new());
}

#[test]
fn v8_reports_each_reversal_on_the_later_row() {
    let reversals = [
        ("cuts", None, "all", None),
        ("cuts", Some(60), "cuts", None),
        ("cuts", Some(3_600), "cuts", Some(60)),
        ("none", None, "cuts", Some(3_600)),
        ("none", None, "all", None),
    ];
    for (first, first_every, then, then_every) in reversals {
        // Listed later first, to show the order is by age, not by row.
        let lines = ladder(&[(9, then, then_every), (2, first, first_every)]);
        assert_eq!(
            lines,
            ["error: V8: retention */9: keeps more than the rule at 2 days"],
            "{first} then {then}"
        );
    }
}

#[test]
fn v8_judges_a_venues_rules_apart_from_the_rest() {
    // Each ladder is judged alone: kraken's `none` at 0 days does not make
    // the no-venue `none` at 0 or coinbase's `all` at 5 keep too much.
    let mut rows = fixture();
    rows.retention = vec![
        rule(Some("kraken"), 0, "none", None),
        rule(None, 0, "none", None),
        rule(Some("kraken"), 90, "none", None),
        rule(None, 100, "none", None),
        rule(Some("coinbase"), 5, "all", None),
    ];
    assert_eq!(lines(&rows), Vec::<String>::new());
    rows.retention
        .push(rule(Some("coinbase"), 10, "cuts", None));
    rows.retention.push(rule(Some("kraken"), 95, "cuts", None));
    assert_eq!(
        lines(&rows),
        ["error: V8: retention kraken/95: keeps more than the rule at 90 days"]
    );
}
