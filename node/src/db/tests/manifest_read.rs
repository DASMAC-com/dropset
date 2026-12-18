//! The manifest's read and load against a real PostgreSQL: every table
//! read back as written, the revision, and the load's three outcomes
//! (`docs/node/manifest.md`, "The manifest in memory").

use std::collections::BTreeSet;

use sqlx::{Connection, PgConnection};

use super::container::start;
use super::manifest_checks::insert;
use crate::db;
use crate::manifest::cases::fixture;
use crate::manifest::{self, LoadError, ManifestRows};

/// `rows` with every list in one order, since the read's order means
/// nothing.
fn sorted(mut rows: ManifestRows) -> ManifestRows {
    fn by_debug<T: std::fmt::Debug>(list: &mut [T]) {
        list.sort_by_key(|row| format!("{row:?}"));
    }
    by_debug(&mut rows.assets);
    by_debug(&mut rows.chains);
    by_debug(&mut rows.tokens);
    by_debug(&mut rows.venues);
    by_debug(&mut rows.markets);
    by_debug(&mut rows.fees);
    by_debug(&mut rows.retention);
    rows
}

async fn change(conn: &mut PgConnection) {
    sqlx::query(
        "INSERT INTO manifest_change (batch, command, tbl, row_key, after, build) \
         VALUES (gen_random_uuid(), 'test', 'manifest_asset', 'ETH', '{}', 'test')",
    )
    .execute(conn)
    .await
    .expect("a change row");
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn the_read_gives_back_every_row_and_the_revision() {
    let (_container, opener) = start().await;

    // Not migrated: the load fails, and never migrates.
    let error = manifest::load(&opener, &BTreeSet::new())
        .await
        .expect_err("no tables");
    assert!(matches!(error, LoadError::Database(_)), "{error:?}");

    db::migrate(&opener).await.expect("migrate");
    let mut conn = db::connect(&opener).await.expect("connect");

    // An untouched manifest: no rows, revision 0, and a good load.
    let empty = manifest::read(&mut conn).await.expect("read");
    assert_eq!(empty, ManifestRows::default());
    let loaded = manifest::load(&opener, &BTreeSet::new())
        .await
        .expect("an empty manifest loads");
    assert_eq!(loaded.revision, 0);
    assert!(loaded.venues.is_empty());

    // Every table written, and two changes: the revision is the highest id.
    let rows = fixture();
    assert_eq!(insert(&mut conn, &rows).await, None, "the fixture goes in");
    change(&mut conn).await;
    change(&mut conn).await;
    let read = manifest::read(&mut conn).await.expect("read");
    assert_eq!(read.revision, 2);
    let written = ManifestRows {
        revision: 2,
        ..rows
    };
    assert_eq!(sorted(read), sorted(written));

    // No RPC list for the fixture's chains: refused at that revision.
    let error = manifest::load(&opener, &BTreeSet::new())
        .await
        .expect_err("refused");
    let LoadError::Refused { rev, errors } = error else {
        panic!("{error:?}");
    };
    assert_eq!(rev, 2);
    assert!(!errors.is_empty());

    // A contract that is not text, past what a JSON parser takes, reaches
    // validation and is refused under V2, never a failed read.
    sqlx::query(
        "UPDATE manifest_venue SET contracts = '{\"router\": 1e400}' \
         WHERE name = 'aerodrome-base'",
    )
    .execute(&mut conn)
    .await
    .expect("a contract that is not text");
    let error = manifest::load(&opener, &BTreeSet::new())
        .await
        .expect_err("refused");
    let LoadError::Refused { errors, .. } = &error else {
        panic!("{error:?}");
    };
    assert!(
        errors
            .iter()
            .any(|line| line.starts_with("error: V2: venue aerodrome-base: contract router: ")),
        "{errors:?}"
    );
    assert!(
        errors.iter().all(|line| line.starts_with("error: V")),
        "{errors:?}"
    );
    conn.close().await.expect("close");
}
