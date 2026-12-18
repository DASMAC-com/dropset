//! The reading `manifest` commands against a real PostgreSQL: the version
//! check before any read, and `list`, `check` and `log` printing what the
//! rows hold (`docs/node/manifest.md`, "The manifest commands").

use std::collections::BTreeSet;

use sqlx::{Connection, PgConnection};

use super::container::start;
use super::manifest_checks::insert;
use crate::db;
use crate::exit::Exit;
use crate::manifest::command::answer_to;
use crate::manifest::loadable;

async fn change(conn: &mut PgConnection, command: &str, after: Option<&str>, note: Option<&str>) {
    sqlx::query(
        "INSERT INTO manifest_change (batch, command, tbl, row_key, before, after, build, note) \
         VALUES (gen_random_uuid(), $1, 'asset', 'ETH', '{}', $2::jsonb, 'test', $3)",
    )
    .bind(command)
    .bind(after)
    .bind(note)
    .execute(conn)
    .await
    .expect("a change row");
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn the_reading_commands_print_what_the_rows_hold() {
    let (_container, opener) = start().await;
    let none = BTreeSet::new();

    // Not migrated: every command stops at the version check, reading
    // nothing and migrating nothing.
    for line in ["list", "check", "log"] {
        let answer = answer_to(&opener, line, &none).await;
        assert_eq!(answer.exit, Exit::Version, "{line}");
        assert!(answer.out.is_empty(), "{line}");
        assert_eq!(answer.err.len(), 1, "{line}");
        assert!(
            answer.err[0].starts_with(&format!(
                "dropset-node manifest {line}: database 0, binary "
            )),
            "{:?}",
            answer.err
        );
        assert!(
            answer.err[0].ends_with(", database-behind"),
            "{:?}",
            answer.err
        );
    }

    db::migrate(&opener).await.expect("migrate");
    let mut conn = db::connect(&opener).await.expect("connect");

    // Empty: revision 0, each table empty, nothing logged.
    let empty = answer_to(&opener, "list", &none).await;
    assert_eq!(empty.exit, Exit::Done);
    assert_eq!(
        empty.out,
        [
            "revision 0",
            "asset (0)",
            "chain (0)",
            "token (0)",
            "venue (0)",
            "market (0)",
            "fee (0)",
            "retention (0)",
        ]
    );
    assert!(answer_to(&opener, "log", &none).await.out.is_empty());

    let rows = loadable();
    assert_eq!(insert(&mut conn, &rows).await, None, "the rows go in");
    change(&mut conn, "set-active", Some("{}"), None).await;
    change(&mut conn, "clear-fee", None, Some("gone")).await;

    // `list` prints every row, at the revision, with its key first.
    let listed = answer_to(&opener, "list --table asset", &none).await;
    let mut expected = vec![
        "revision 2".to_owned(),
        format!("asset ({})", rows.assets.len()),
    ];
    let mut symbols: Vec<&str> = rows.assets.iter().map(|a| a.symbol.as_str()).collect();
    symbols.sort_unstable();
    expected.extend(symbols.iter().map(|s| format!("  {s} symbol={s}")));
    assert_eq!(listed.out, expected);
    let all = answer_to(&opener, "list --json", &none).await;
    let object: serde_json::Value = serde_json::from_str(&all.out[0]).expect("json");
    assert_eq!(object["revision"], 2);
    assert_eq!(
        object["tables"]["market"].as_array().map(Vec::len),
        Some(rows.markets.len())
    );

    // `check`: refused with no chain names, good with the fixture's.
    let refused = answer_to(&opener, "check", &none).await;
    assert_eq!(refused.exit, Exit::Refused);
    assert_eq!(
        refused.err.last().map(String::as_str),
        Some("refused: the node would not load this manifest")
    );
    let chains: BTreeSet<String> = rows.chains.iter().map(|c| c.name.clone()).collect();
    let good = answer_to(&opener, "check", &chains).await;
    assert_eq!(good.exit, Exit::Done, "{:?}", good.err);
    assert!(
        good.out[0].starts_with("ok: revision 2, "),
        "{:?}",
        good.out
    );

    // `log`: newest first, each kind, the note last, and the limit.
    let logged = answer_to(&opener, "log", &none).await;
    assert_eq!(logged.out.len(), 2);
    assert!(logged.out[0].starts_with("2 "), "{:?}", logged.out);
    assert!(
        logged.out[0].ends_with(" clear-fee asset ETH cleared gone"),
        "{:?}",
        logged.out
    );
    assert!(
        logged.out[1].ends_with(" set-active asset ETH changed"),
        "{:?}",
        logged.out
    );
    assert_eq!(
        answer_to(&opener, "log --limit 1", &none).await.out.len(),
        1
    );

    conn.close().await.expect("close");
}
