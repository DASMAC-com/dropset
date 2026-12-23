//! The changing commands' order against a real PostgreSQL: a refusal and
//! a dry run write nothing, a run writes its rows and change records, and
//! a second command waiting on the lock stops (`docs/node/manifest.md`,
//! "The changing commands").

use std::collections::BTreeSet;

use sqlx::{Connection, PgConnection};

use super::container::start;
use super::manifest_checks::insert;
use crate::db;
use crate::exit::Exit;
use crate::manifest::command::{apply, Answer, Flags, Run, LOCK};
use crate::manifest::{loadable, read, ManifestRows};
use crate::pid_file::Signalled;

async fn records(conn: &mut PgConnection) -> i64 {
    sqlx::query_scalar("SELECT count(*) FROM manifest_change")
        .fetch_one(conn)
        .await
        .expect("a count")
}

/// Switches the first market off.
fn switch_off(rows: &mut ManifestRows) -> Result<(), Answer> {
    let market = rows.markets.first_mut().expect("a market");
    market.active = false;
    Ok(())
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn a_change_writes_its_rows_or_nothing() {
    let (_container, opener) = start().await;
    db::migrate(&opener).await.expect("migrate");
    let mut conn = db::connect(&opener).await.expect("connect");
    let rows = loadable();
    assert_eq!(insert(&mut conn, &rows).await, None, "the rows go in");
    let chains: BTreeSet<String> = rows.chains.iter().map(|c| c.name.clone()).collect();
    let stored = read(&mut conn).await.expect("read");
    let id = stored.markets[0].id.clone();
    let no_signal = || -> Signalled { panic!("signalled") };

    // A refusal: every violation, nothing written, no signal.
    let plain = Flags::default();
    let none = BTreeSet::new();
    let run = Run {
        name: "try",
        flags: &plain,
        rpc_chains: &none,
    };
    let refused = apply(&mut conn, &run, switch_off, no_signal)
        .await
        .expect("runs");
    assert_eq!(refused.exit, Exit::Refused);
    assert_eq!(
        refused.err.last().map(String::as_str),
        Some("refused: nothing was written")
    );
    assert_eq!(read(&mut conn).await.expect("read"), stored);
    assert_eq!(records(&mut conn).await, 0);

    // A dry run: the same lines, then the dry run's, and nothing kept.
    let dry = Flags {
        dry_run: true,
        ..Flags::default()
    };
    let run = Run {
        name: "try",
        flags: &dry,
        rpc_chains: &chains,
    };
    let answer = apply(&mut conn, &run, switch_off, no_signal)
        .await
        .expect("runs");
    assert_eq!(answer.exit, Exit::Done, "{:?}", answer.err);
    assert_eq!(
        answer.out,
        [
            format!("changed market {id}: active true -> false"),
            "revision 1".to_owned(),
            "dry run: nothing was written".to_owned(),
        ]
    );
    assert_eq!(read(&mut conn).await.expect("read"), stored);
    assert_eq!(records(&mut conn).await, 0);

    // A second command waits for the lock to its statement limit, shortened
    // here, then stops; nothing was written.
    let mut holder = db::connect(&opener).await.expect("connect");
    let mut held = holder.begin().await.expect("begin");
    sqlx::query("SELECT pg_advisory_xact_lock($1)")
        .bind(LOCK)
        .execute(&mut *held)
        .await
        .expect("the lock");
    sqlx::query("SET statement_timeout = '1s'")
        .execute(&mut conn)
        .await
        .expect("a short limit");
    let noted = Flags {
        note: Some("paused for the upgrade".to_owned()),
        ..Flags::default()
    };
    let run = Run {
        name: "try",
        flags: &noted,
        rpc_chains: &chains,
    };
    let busy = apply(&mut conn, &run, switch_off, no_signal)
        .await
        .expect("runs");
    assert_eq!(busy.exit, Exit::Failed);
    assert_eq!(
        busy.err,
        ["dropset-node manifest try: another manifest command is running"]
    );
    held.rollback().await.expect("rollback");
    assert_eq!(records(&mut conn).await, 0);

    // A clear of any row but a fee or a retention row: refused before any
    // write, here an asset nothing refers to.
    sqlx::query("INSERT INTO manifest_asset (symbol) VALUES ('ZZZ')")
        .execute(&mut conn)
        .await
        .expect("an unused asset");
    let cleared = apply(
        &mut conn,
        &run,
        |rows: &mut ManifestRows| {
            rows.assets.retain(|asset| asset.symbol != "ZZZ");
            Ok(())
        },
        no_signal,
    )
    .await
    .expect("runs");
    assert_eq!(cleared.exit, Exit::Failed, "{:?}", cleared.err);
    assert!(
        cleared.err[0].ends_with(": only a fee or a retention row is cleared"),
        "{:?}",
        cleared.err
    );
    assert_eq!(records(&mut conn).await, 0);

    // The run: the row and its noted record written, then the signal.
    let answer = apply(&mut conn, &run, switch_off, || Signalled::NoNode)
        .await
        .expect("runs");
    assert_eq!(answer.exit, Exit::Done, "{:?}", answer.err);
    // The dry run's rolled-back record took an id, so the revision is the
    // stored one, not the dry run's.
    let now = read(&mut conn).await.expect("read");
    assert_eq!(
        answer.out[1..],
        [
            format!("revision {}", now.revision),
            "no running node; the manifest is read at the next start".to_owned()
        ]
    );
    assert_eq!(records(&mut conn).await, 1);
    assert!(!now.markets[0].active);
    let note: Option<String> = sqlx::query_scalar("SELECT note FROM manifest_change")
        .fetch_one(&mut conn)
        .await
        .expect("the record");
    assert_eq!(note.as_deref(), Some("paused for the upgrade"));

    holder.close().await.expect("close");
    conn.close().await.expect("close");
}
