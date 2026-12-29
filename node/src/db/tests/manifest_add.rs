//! The adding `manifest` commands against a real PostgreSQL: one row of
//! every kind added in order, read back and logged; then the same row
//! added again, and one that differs (`docs/node/manifest.md`, "The adding
//! commands").

use std::collections::BTreeSet;

use sqlx::Connection;

use super::container::start;
use crate::db;
use crate::exit::Exit;
use crate::manifest::command::answer_to;
use crate::manifest::read;

const NO_NODE: &str = "no running node; the manifest is read at the next start";

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn a_row_of_every_kind_is_added_once() {
    let (_container, opener) = start().await;
    db::migrate(&opener).await.expect("migrate");
    let chains = BTreeSet::from(["base".to_owned()]);
    let usdc = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
    let factory = "0x5e7BB104d84c7CB9B682AaC2F3d509f5F406809A";
    let quoter = "0x254cF9E1E6e233aa1AC962CB9B05b2cfeAaE15b0";
    let pool = "0xE846373C1a92B167b4E9cd5d8E4d6B1Db9E90EC7";
    let lower = str::to_ascii_lowercase;

    // Each command line and the lines it prints before the revision.
    let adds: Vec<(String, Vec<String>)> = vec![
        (
            "add-asset --symbol USDC".to_owned(),
            vec!["added asset USDC".to_owned()],
        ),
        (
            "add-asset --symbol EURC".to_owned(),
            vec!["added asset EURC".to_owned()],
        ),
        (
            "add-chain --name base --kind evm --gas-asset USDC --undo-depth 64 --chain-id 8453"
                .to_owned(),
            vec!["added chain base".to_owned()],
        ),
        (
            format!("add-token --asset USDC --chain base --address {usdc} --decimals 6"),
            vec![
                "added token USDC@base".to_owned(),
                format!("  address {}", lower(usdc)),
            ],
        ),
        (
            "add-token --asset EURC --chain base --decimals 6 \
             --address 0x60a3e35cc302bfa44cb288bc5a4f316fdb1adb42"
                .to_owned(),
            vec![
                "added token EURC@base".to_owned(),
                "  address 0x60a3e35cc302bfa44cb288bc5a4f316fdb1adb42".to_owned(),
            ],
        ),
        (
            format!(
                "add-venue --exchange aerodrome --chain base --contract quoter={quoter} \
                 --contract factory={factory}"
            ),
            vec![
                "added venue aerodrome-base".to_owned(),
                format!("  contract factory {}", lower(factory)),
                format!("  contract quoter {}", lower(quoter)),
            ],
        ),
        (
            format!("add-market --venue aerodrome-base --base EURC --quote USDC --address {pool}"),
            vec![format!("added market aerodrome-base:{}", lower(pool))],
        ),
    ];
    for (revision, (line, printed)) in (1..).zip(&adds) {
        let answer = answer_to(&opener, line, &chains).await;
        assert_eq!(answer.exit, Exit::Done, "{line}: {:?}", answer.err);
        let mut expected = printed.clone();
        expected.extend([format!("revision {revision}"), NO_NODE.to_owned()]);
        assert_eq!(answer.out, expected, "{line}");
    }

    let listed = answer_to(&opener, "list", &chains).await;
    assert_eq!(
        listed.out,
        [
            "revision 7".to_owned(),
            "asset (2)".to_owned(),
            "  EURC symbol=EURC".to_owned(),
            "  USDC symbol=USDC".to_owned(),
            "chain (1)".to_owned(),
            "  base name=base kind=evm chain_id=8453 confirmations=0 undo_depth=64 \
             data_fee=none gas_asset=USDC"
                .to_owned(),
            "token (2)".to_owned(),
            "  EURC@base asset=EURC chain=base \
             address=0x60a3e35cc302bfa44cb288bc5a4f316fdb1adb42 decimals=6"
                .to_owned(),
            format!(
                "  USDC@base asset=USDC chain=base address={} decimals=6",
                lower(usdc)
            ),
            "venue (1)".to_owned(),
            format!(
                "  aerodrome-base name=aerodrome-base exchange=aerodrome chain=base \
                 contracts={{\"factory\":\"{}\",\"quoter\":\"{}\"}}",
                lower(factory),
                lower(quoter)
            ),
            "market (1)".to_owned(),
            format!(
                "  aerodrome-base:{pool} id=aerodrome-base:{pool} venue=aerodrome-base \
                 base=EURC quote=USDC address={pool}",
                pool = lower(pool)
            ),
            "fee (0)".to_owned(),
            "retention (0)".to_owned(),
        ]
    );

    // One record each, in the order added, with no `before`.
    let mut conn = db::connect(&opener).await.expect("connect");
    let records: Vec<(String, String, bool)> = sqlx::query_as(
        "SELECT command, tbl, before IS NULL AND after IS NOT NULL FROM manifest_change ORDER BY id",
    )
    .fetch_all(&mut conn)
    .await
    .expect("the records");
    let expected = [
        ("add-asset", "asset"),
        ("add-asset", "asset"),
        ("add-chain", "chain"),
        ("add-token", "token"),
        ("add-token", "token"),
        ("add-venue", "venue"),
        ("add-market", "market"),
    ]
    .map(|(command, table)| (command.to_owned(), table.to_owned(), true));
    assert_eq!(records, expected);

    // The same rows again: already there, no signal line, nothing written.
    let stored = read(&mut conn).await.expect("read");
    for (line, printed) in &adds {
        let again = answer_to(&opener, line, &chains).await;
        assert_eq!(again.exit, Exit::Done, "{line}: {:?}", again.err);
        let there = printed[0].replace("added", "already there:");
        assert_eq!(again.out, [there], "{line}");
    }

    // One that differs: each column named, nothing written.
    let differs = answer_to(
        &opener,
        "add-chain --name base --kind evm --gas-asset EURC --undo-depth 65 --chain-id 8453",
        &chains,
    )
    .await;
    assert_eq!(differs.exit, Exit::Refused);
    assert!(differs.out.is_empty());
    assert_eq!(
        differs.err,
        [
            "error: chain base: already there with undo_depth 64, not 65",
            "error: chain base: already there with gas_asset USDC, not EURC",
            "refused: nothing was written",
        ]
    );
    assert_eq!(read(&mut conn).await.expect("read"), stored);

    conn.close().await.expect("close");
}
