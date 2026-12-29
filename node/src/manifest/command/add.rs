//! The commands that add one row (`docs/node/manifest.md`, "The adding
//! commands"): each command's flags to its row, and the change they hand
//! the common order. A flag left out takes its column's default.

use std::collections::BTreeMap;

use super::args::{Parsed, Refusal};
use super::change::{self, Run};
use super::new_row::{
    place, AssetValues, ChainValues, MarketValues, NewRow, Placed, TokenValues, VenueValues,
};
use super::Answer;
use crate::manifest::rows::ManifestRows;

/// `add-asset`: the symbol as typed.
pub fn asset(parsed: &Parsed) -> Result<NewRow, Refusal> {
    Ok(AssetValues {
        symbol: text(parsed, "symbol")?,
    }
    .into())
}

/// `add-chain`. A kind or data fee of another word is a usage error here,
/// since validation judges them only on a chain a market uses.
pub fn chain(parsed: &Parsed) -> Result<NewRow, Refusal> {
    let kind = text(parsed, "kind")?;
    if !["evm", "solana"].contains(&kind.as_str()) {
        return Err(Refusal::BadValue("kind"));
    }
    let data_fee = parsed.value("data-fee").map(str::to_owned);
    if data_fee
        .as_deref()
        .is_some_and(|word| !["none", "op_stack"].contains(&word))
    {
        return Err(Refusal::BadValue("data-fee"));
    }
    Ok(ChainValues {
        name: text(parsed, "name")?,
        kind,
        chain_id: parsed.number("chain-id")?,
        confirmations: parsed.number("confirmations")?,
        undo_depth: needed(parsed.number("undo-depth")?, "undo-depth")?,
        poll_secs: parsed.number("poll-secs")?,
        data_fee,
        gas_asset: text(parsed, "gas-asset")?,
    }
    .into())
}

/// `add-token`.
pub fn token(parsed: &Parsed) -> Result<NewRow, Refusal> {
    Ok(TokenValues {
        asset: text(parsed, "asset")?,
        chain: text(parsed, "chain")?,
        address: text(parsed, "address")?,
        decimals: needed(parsed.number("decimals")?, "decimals")?,
    }
    .into())
}

/// `add-venue`. A `--contract` is `<name>=<address>`, split at the first
/// `=`, neither side empty and no name twice.
pub fn venue(parsed: &Parsed) -> Result<NewRow, Refusal> {
    const BAD: Refusal = Refusal::BadValue("contract");
    let mut contracts = BTreeMap::new();
    for value in parsed.values("contract") {
        let (name, address) = value.split_once('=').ok_or(BAD)?;
        if name.is_empty() || address.is_empty() {
            return Err(BAD);
        }
        if contracts
            .insert(name.to_owned(), address.to_owned())
            .is_some()
        {
            return Err(BAD);
        }
    }
    Ok(VenueValues {
        exchange: text(parsed, "exchange")?,
        chain: parsed.value("chain").map(str::to_owned),
        contracts,
        depth: parsed.number("depth")?,
        reconcile_secs: parsed.number("reconcile-secs")?,
        active: !parsed.has("inactive"),
    }
    .into())
}

/// `add-market`. The decimals come together or not at all, as do the key
/// flags.
pub fn market(parsed: &Parsed) -> Result<NewRow, Refusal> {
    paired(parsed, "base-decimals", "quote-decimals")?;
    paired(parsed, "key-fee", "key-tick-spacing")?;
    Ok(MarketValues {
        venue: text(parsed, "venue")?,
        base: text(parsed, "base")?,
        quote: text(parsed, "quote")?,
        address: parsed.value("address").map(str::to_owned),
        base_decimals: parsed.number("base-decimals")?,
        quote_decimals: parsed.number("quote-decimals")?,
        key_fee: parsed.number("key-fee")?,
        key_tick_spacing: parsed.number("key-tick-spacing")?,
        active: !parsed.has("inactive"),
    }
    .into())
}

fn text(parsed: &Parsed, name: &'static str) -> Result<String, Refusal> {
    needed(parsed.value(name).map(str::to_owned), name)
}

fn needed<T>(value: Option<T>, name: &'static str) -> Result<T, Refusal> {
    value.ok_or(Refusal::Missing(name))
}

fn paired(parsed: &Parsed, one: &'static str, other: &'static str) -> Result<(), Refusal> {
    match (parsed.has(one), parsed.has(other)) {
        (true, false) => Err(Refusal::Missing(other)),
        (false, true) => Err(Refusal::Missing(one)),
        _ => Ok(()),
    }
}

/// The change an adding command makes: the row among the rows, or the
/// answer that ends the run with nothing written, for a row already there.
pub fn edit(rows: &mut ManifestRows, new: NewRow, run: &Run<'_>) -> Result<(), Answer> {
    let there = format!("already there: {} {}", new.row().table(), new.row().key());
    match place(rows, new) {
        Placed::Added => Ok(()),
        Placed::Same => Err(change::unchanged(run, rows.revision, there)),
        Placed::Differs(errors) => Err(change::refused(run, rows.revision, errors)),
    }
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;

    use serde_json::{json, Value};

    use super::super::args::{self, parse, Usage};
    use super::super::change::Flags;
    use super::*;
    use crate::exit::Exit;
    use crate::manifest::rows::{AssetRow, ChainRow, MarketRow, TokenRow, VenueRow};

    type Build = fn(&Parsed) -> Result<NewRow, Refusal>;

    fn built(usage: &Usage, build: Build, line: &str) -> Result<NewRow, Refusal> {
        let words: Vec<String> = line.split_whitespace().map(str::to_owned).collect();
        build(&parse(usage, &words)?)
    }

    const HEX: &str = "0xABCDEFabcdef0123456789ABCDEFabcdef012345";
    const LOWER: &str = "0xabcdefabcdef0123456789abcdefabcdef012345";
    const SOLANA: &str = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v";

    #[test]
    fn an_asset_keeps_its_capitals() {
        let add = |line| built(&args::ADD_ASSET, asset, line);
        assert_eq!(
            add("--symbol cbBTC"),
            Ok(NewRow::Asset(AssetRow {
                symbol: "cbBTC".to_owned()
            }))
        );
        assert_eq!(add("--json"), Err(Refusal::Missing("symbol")));
    }

    #[test]
    fn a_chain_takes_the_columns_defaults() {
        let add = |line: &str| built(&args::ADD_CHAIN, chain, line);
        let least = "--name base --kind evm --gas-asset ETH --undo-depth 0";
        let row = ChainRow {
            name: "base".to_owned(),
            kind: "evm".to_owned(),
            chain_id: None,
            confirmations: 0,
            undo_depth: 0,
            poll_secs: None,
            data_fee: "none".to_owned(),
            gas_asset: "ETH".to_owned(),
        };
        assert_eq!(add(least), Ok(NewRow::Chain(row.clone())));
        assert_eq!(
            add(&format!(
                "--data-fee op_stack --poll-secs 2 --confirmations 1 --chain-id 8453 {least}"
            )),
            Ok(NewRow::Chain(ChainRow {
                chain_id: Some(8453),
                confirmations: 1,
                poll_secs: Some(2),
                data_fee: "op_stack".to_owned(),
                ..row
            }))
        );
        for (line, refusal) in [
            ("--kind evm --gas-asset E --undo-depth 1", "name"),
            ("--name b --gas-asset E --undo-depth 1", "kind"),
            ("--name b --kind evm --undo-depth 1", "gas-asset"),
            ("--name b --kind evm --gas-asset E", "undo-depth"),
        ] {
            assert_eq!(add(line), Err(Refusal::Missing(refusal)), "{line}");
        }
        for (more, refusal) in [
            ("--data-fee arbitrum", "data-fee"),
            ("--chain-id -1", "chain-id"),
            ("--confirmations 2147483648", "confirmations"),
            ("--poll-secs 1.5", "poll-secs"),
        ] {
            assert_eq!(
                add(&format!("{least} {more}")),
                Err(Refusal::BadValue(refusal)),
                "{more}"
            );
        }
        assert_eq!(
            add("--name b --kind move --gas-asset E --undo-depth 1"),
            Err(Refusal::BadValue("kind"))
        );
        assert_eq!(
            add("--name b --kind evm --gas-asset E --undo-depth -1"),
            Err(Refusal::BadValue("undo-depth"))
        );
    }

    #[test]
    fn a_hex_token_address_is_lower_cased_and_a_solana_one_kept() {
        let add = |line: &str| built(&args::ADD_TOKEN, token, line);
        let row = |chain: &str, address: &str| {
            Ok(NewRow::Token(TokenRow {
                asset: "USDC".to_owned(),
                chain: chain.to_owned(),
                address: address.to_owned(),
                decimals: 6,
            }))
        };
        for (chain, typed, stored) in [("base", HEX, LOWER), ("solana", SOLANA, SOLANA)] {
            let line = format!("--asset USDC --chain {chain} --address {typed} --decimals 6");
            assert_eq!(add(&line), row(chain, stored), "{line}");
        }
        for (line, refusal) in [
            ("--chain b --address a --decimals 6", "asset"),
            ("--asset A --address a --decimals 6", "chain"),
            ("--asset A --chain b --decimals 6", "address"),
            ("--asset A --chain b --address a", "decimals"),
        ] {
            assert_eq!(add(line), Err(Refusal::Missing(refusal)), "{line}");
        }
        assert_eq!(
            add("--asset A --chain b --address a --decimals 32768"),
            Err(Refusal::BadValue("decimals"))
        );
    }

    #[test]
    fn a_venues_name_is_derived_and_its_contracts_split_at_the_first_equals() {
        let add = |line: &str| built(&args::ADD_VENUE, venue, line);
        let kraken = VenueRow {
            name: "kraken".to_owned(),
            exchange: "kraken".to_owned(),
            chain: None,
            contracts: BTreeMap::new(),
            depth: Some(25),
            reconcile_secs: None,
            active: true,
        };
        assert_eq!(
            add("--exchange kraken --depth 25"),
            Ok(NewRow::Venue(kraken))
        );
        assert_eq!(
            add(&format!(
                "--exchange aerodrome --contract quoter=a=b --chain base --inactive \
                 --reconcile-secs 60 --contract factory={HEX}"
            )),
            Ok(NewRow::Venue(VenueRow {
                name: "aerodrome-base".to_owned(),
                exchange: "aerodrome".to_owned(),
                chain: Some("base".to_owned()),
                contracts: [("factory", LOWER), ("quoter", "a=b")]
                    .map(|(name, address)| (name.to_owned(), address.to_owned()))
                    .into(),
                depth: None,
                reconcile_secs: Some(60),
                active: false,
            }))
        );
        assert_eq!(add("--chain base"), Err(Refusal::Missing("exchange")));
        for bad in [
            "--contract factory",
            "--contract =0x1",
            "--contract factory=",
            "--contract factory=a --contract factory=b",
        ] {
            assert_eq!(
                add(&format!("--exchange aerodrome {bad}")),
                Err(Refusal::BadValue("contract")),
                "{bad}"
            );
        }
        for flag in ["depth", "reconcile-secs"] {
            assert_eq!(
                add(&format!("--exchange kraken --{flag} x")),
                Err(Refusal::BadValue(flag))
            );
        }
    }

    #[test]
    fn a_markets_id_is_derived_and_its_pairs_come_whole() {
        let add = |line: &str| built(&args::ADD_MARKET, market, line);
        let least = "--venue kraken --base ETH --quote USD";
        let row = MarketRow {
            id: "kraken:ETH-USD".to_owned(),
            venue: "kraken".to_owned(),
            base: "ETH".to_owned(),
            quote: "USD".to_owned(),
            address: None,
            base_decimals: Some(8),
            quote_decimals: Some(4),
            key_fee: None,
            key_tick_spacing: None,
            active: true,
        };
        assert_eq!(
            add(&format!("{least} --quote-decimals 4 --base-decimals 8")),
            Ok(NewRow::Market(row.clone()))
        );
        assert_eq!(
            add(&format!(
                "{least} --address {HEX} --key-fee 500 --key-tick-spacing 10 --inactive"
            )),
            Ok(NewRow::Market(MarketRow {
                id: format!("kraken:{LOWER}"),
                address: Some(LOWER.to_owned()),
                base_decimals: None,
                quote_decimals: None,
                key_fee: Some(500),
                key_tick_spacing: Some(10),
                active: false,
                ..row
            }))
        );
        for (line, refusal) in [
            ("--base ETH --quote USD".to_owned(), "venue"),
            ("--venue kraken --quote USD".to_owned(), "base"),
            ("--venue kraken --base ETH".to_owned(), "quote"),
            (format!("{least} --base-decimals 8"), "quote-decimals"),
            (format!("{least} --quote-decimals 4"), "base-decimals"),
            (format!("{least} --key-fee 500"), "key-tick-spacing"),
            (format!("{least} --key-tick-spacing 10"), "key-fee"),
        ] {
            assert_eq!(add(&line), Err(Refusal::Missing(refusal)), "{line}");
        }
        for (pair, refusal) in [
            ("--base-decimals x --quote-decimals 4", "base-decimals"),
            ("--base-decimals 8 --quote-decimals x", "quote-decimals"),
            ("--key-fee x --key-tick-spacing 10", "key-fee"),
            ("--key-fee 500 --key-tick-spacing x", "key-tick-spacing"),
        ] {
            assert_eq!(
                add(&format!("{least} {pair}")),
                Err(Refusal::BadValue(refusal)),
                "{pair}"
            );
        }
    }

    #[test]
    fn a_row_already_there_ends_the_run() {
        let zzz = || {
            NewRow::from(AssetValues {
                symbol: "ZZZ".to_owned(),
            })
        };
        let token = |decimals| {
            NewRow::from(TokenValues {
                asset: "ZZZ".to_owned(),
                chain: "base".to_owned(),
                address: HEX.to_owned(),
                decimals,
            })
        };
        let mut rows = ManifestRows {
            revision: 4,
            ..ManifestRows::default()
        };
        let none = BTreeSet::new();
        let (plain, as_json) = (
            Flags::default(),
            Flags {
                json: true,
                ..Flags::default()
            },
        );
        let run = |flags| Run {
            name: "add-token",
            flags,
            rpc_chains: &none,
        };
        assert_eq!(edit(&mut rows, zzz(), &run(&plain)), Ok(()));
        assert_eq!(edit(&mut rows, token(6), &run(&plain)), Ok(()));
        let before = rows.clone();

        let same = edit(&mut rows, token(6), &run(&plain)).expect_err("there");
        assert_eq!(same.out, ["already there: token ZZZ@base"]);
        assert!(same.err.is_empty());
        assert_eq!(same.exit, Exit::Done);

        let differs = edit(&mut rows, token(7), &run(&plain)).expect_err("differs");
        assert!(differs.out.is_empty());
        assert_eq!(
            differs.err,
            [
                "error: token ZZZ@base: already there with decimals 6, not 7",
                "refused: nothing was written",
            ]
        );
        assert_eq!(differs.exit, Exit::Refused);

        for (decimals, exit, errors) in [
            (6, Exit::Done, json!([])),
            (
                7,
                Exit::Refused,
                json!(["error: token ZZZ@base: already there with decimals 6, not 7"]),
            ),
        ] {
            let answer = edit(&mut rows, token(decimals), &run(&as_json)).expect_err("ends");
            assert_eq!(answer.exit, exit);
            let object: Value = serde_json::from_str(&answer.out[0]).expect("json");
            assert_eq!(
                object,
                json!({
                    "command": "add-token",
                    "revision": 4,
                    "dry_run": false,
                    "changes": [],
                    "signal": "skipped",
                    "errors": errors,
                })
            );
        }
        assert_eq!(rows, before);
    }
}
