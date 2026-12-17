// cspell:word adbin
// cspell:word adnum
// cspell:word adrelid
// cspell:word attcollation
// cspell:word attgenerated
// cspell:word attidentity
// cspell:word attisdropped
// cspell:word attname
// cspell:word attnotnull
// cspell:word attnum
// cspell:word attrdef
// cspell:word attrelid
// cspell:word atttypid
// cspell:word atttypmod
// cspell:word conname
// cspell:word connamespace
// cspell:word conrelid
// cspell:word constraintdef
// cspell:word indexdef
// cspell:word plpgsql
// cspell:word regcollation
// cspell:word regnamespace
// cspell:word relkind
// cspell:word relname
// cspell:word relnamespace
// cspell:word schemaname
// cspell:word tablename
// cspell:word tgisinternal
// cspell:word tgrelid
// cspell:word triggerdef
// cspell:word timestamptz

//! The seeded migration test: every migration after the first ships a seed,
//! inserts valid for the schema just before it, and its down file must give
//! back the schema and the rows that seed laid down. The empty-database pass
//! in `container.rs` proves the files run; this proves a down file restores.
//! The container tests are `#[ignore]`d like the rest, so `make test-postgres`
//! runs them. See `docs/node.md`, "The database".
//!
//! SQLx reads every `.sql` file directly in `node/migrations/` as a
//! migration, so the seeds sit one directory down, in `node/migrations/seeds/`,
//! where it does not look.

use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet};

use sqlx::migrate::{Migration, Migrator};
use sqlx::{Connection, PgConnection};

use super::container::{set_with, start};
use super::PASSWORD;
use crate::db::migrate::{marked_rows_not_restored, migrate_with, revert_with, ROWS_NOT_RESTORED};
use crate::db::{self, Opener, MIGRATOR};
use crate::settings::{DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER};

/// Seed files by file name, `NNNN_name.seed.sql`, with their text.
type Seeds = BTreeMap<String, String>;

const SEEDS_DIR: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/migrations/seeds");

/// The seeds in the tree; none while the directory does not exist.
fn seeds_on_disk() -> Seeds {
    let Ok(entries) = std::fs::read_dir(SEEDS_DIR) else {
        return Seeds::new();
    };
    entries
        .map(|entry| {
            let path = entry.expect("a seed directory entry").path();
            let name = path.file_name().expect("a file name").to_string_lossy();
            let sql = std::fs::read_to_string(&path)
                .unwrap_or_else(|e| panic!("read {}: {e}", path.display()));
            (name.into_owned(), sql)
        })
        .collect()
}

/// The seed file a migration owes. SQLx turns the file name's underscores
/// into the description's spaces; this turns them back.
fn seed_name(up: &Migration) -> String {
    format!(
        "{:04}_{}.seed.sql",
        up.version,
        up.description.replace(' ', "_")
    )
}

/// The up migrations after the first, ascending: the ones owing a seed.
fn seeded_ups(set: &Migrator) -> Vec<&Migration> {
    let mut ups: Vec<_> = set
        .iter()
        .filter(|m| !m.migration_type.is_down_migration())
        .collect();
    ups.sort_by_key(|m| m.version);
    ups.into_iter().skip(1).collect()
}

/// Every migration after the first has its seed, and every seed its
/// migration; a refusal names the file.
fn check_seed_files(set: &Migrator, seeds: &Seeds) -> Result<(), String> {
    let owed: BTreeSet<String> = seeded_ups(set).into_iter().map(seed_name).collect();
    if let Some(missing) = owed.iter().find(|name| !seeds.contains_key(*name)) {
        return Err(format!(
            "add node/migrations/seeds/{missing}: every migration after the first ships a seed"
        ));
    }
    if let Some(stray) = seeds.keys().find(|name| !owed.contains(*name)) {
        return Err(format!(
            "node/migrations/seeds/{stray} names no migration after the first"
        ));
    }
    Ok(())
}

/// The public schema's tables as they stand, bookkeeping aside.
#[derive(Debug, Default, PartialEq, Eq)]
struct Snapshot {
    /// Per table: its columns, constraints, indexes and triggers, a sorted
    /// line each. Functions, types and sequences outside a table are not
    /// compared.
    /// A column's position is left out: a down file that re-adds a dropped
    /// column cannot put it back in place, and nothing reads by position.
    schema: BTreeMap<String, Vec<String>>,
    /// Per table: its rows as JSON, one per line, sorted.
    rows: BTreeMap<String, String>,
}

impl Snapshot {
    fn row_count(&self) -> usize {
        self.rows.values().map(|rows| rows.lines().count()).sum()
    }
}

/// Every line keys on the bare table name. A column's type is read with its
/// modifier (`varchar(32)`, not `varchar`), with its collation, identity and
/// generated kind.
const SCHEMA: &str = "\
    SELECT c.relname::text, format( \
        'column %s %s collate=%s null=%s identity=%s generated=%s default=%s', \
        a.attname, format_type(a.atttypid, a.atttypmod), a.attcollation::regcollation, \
        NOT a.attnotnull, a.attidentity, a.attgenerated, \
        pg_get_expr(d.adbin, d.adrelid)) \
    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid \
    LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum \
    WHERE c.relnamespace = 'public'::regnamespace \
        AND c.relkind IN ('r', 'p', 'v', 'm') AND a.attnum > 0 AND NOT a.attisdropped \
    UNION ALL \
    SELECT c.relname::text, \
        format('constraint %s %s', k.conname, pg_get_constraintdef(k.oid)) \
    FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid \
    WHERE k.connamespace = 'public'::regnamespace \
    UNION ALL \
    SELECT tablename::text, indexdef FROM pg_indexes WHERE schemaname = 'public' \
    UNION ALL \
    SELECT c.relname::text, pg_get_triggerdef(t.oid) \
    FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid \
    WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal \
    ORDER BY 1, 2";

async fn snapshot(conn: &mut PgConnection) -> Snapshot {
    let lines: Vec<(String, String)> = sqlx::query_as(SCHEMA)
        .fetch_all(&mut *conn)
        .await
        .expect("read the schema");
    let mut snapshot = Snapshot::default();
    for (table, line) in lines {
        if table != "_sqlx_migrations" {
            snapshot.schema.entry(table).or_default().push(line);
        }
    }
    for table in snapshot.schema.keys() {
        // The name comes from the catalog, quoted as an identifier.
        let sql = format!(
            r#"SELECT coalesce(string_agg(to_jsonb(t)::text, E'\n' ORDER BY to_jsonb(t)::text), '') FROM "{}" t"#,
            table.replace('"', "\"\"")
        );
        let rows: String = sqlx::query_scalar(&sql)
            .fetch_one(&mut *conn)
            .await
            .unwrap_or_else(|e| panic!("read {table}: {e}"));
        snapshot.rows.insert(table.clone(), rows);
    }
    snapshot
}

/// The tables whose schema, or with `rows` whose rows, differ.
fn differing(before: &Snapshot, after: &Snapshot, rows: bool) -> Vec<String> {
    let tables: BTreeSet<&String> = before.schema.keys().chain(after.schema.keys()).collect();
    tables
        .into_iter()
        .filter(|t| {
            before.schema.get(*t) != after.schema.get(*t)
                || (rows && before.rows.get(*t) != after.rows.get(*t))
        })
        .cloned()
        .collect()
}

/// `set` cut to the migrations at or below `version`: the binary at that
/// version.
fn cut_to(set: &Migrator, version: i64) -> Migrator {
    Migrator {
        migrations: Cow::Owned(
            set.iter()
                .filter(|m| m.version <= version)
                .cloned()
                .collect(),
        ),
        ignore_missing: set.ignore_missing,
        locking: set.locking,
        no_tx: set.no_tx,
    }
}

/// One migration the check ran, and whether it compared rows.
#[derive(Debug, PartialEq, Eq)]
struct Checked {
    version: i64,
    rows_compared: bool,
}

impl Checked {
    fn line(&self) -> String {
        if self.rows_compared {
            format!("migration {}: schema and rows restored", self.version)
        } else {
            format!(
                "migration {}: schema restored; rows not compared, its down file is marked \
                 `{ROWS_NOT_RESTORED}`",
                self.version
            )
        }
    }
}

/// The check on an empty database: for each migration after the first, in
/// order, load its seed at the version before it, record, go up, come down,
/// and compare; then go up again for the next. A down file marked
/// [`ROWS_NOT_RESTORED`] is held to the schema only.
async fn check_seeded(
    opener: &Opener,
    set: &Migrator,
    seeds: &Seeds,
) -> Result<Vec<Checked>, String> {
    check_seed_files(set, seeds)?;
    let failed = |e: db::DbError| e.to_string();
    let Some(first) = set.iter().map(|m| m.version).min() else {
        return Ok(Vec::new());
    };
    migrate_with(opener, &cut_to(set, first))
        .await
        .map_err(failed)?;
    let mut conn = db::connect(opener).await.map_err(failed)?;
    let mut before = first;
    let mut checked = Vec::new();
    for up in seeded_ups(set) {
        let name = seed_name(up);
        let unseeded = snapshot(&mut conn).await.row_count();
        sqlx::raw_sql(&seeds[&name])
            .execute(&mut conn)
            .await
            .map_err(|e| format!("{name}: {e}"))?;
        let seeded = snapshot(&mut conn).await;
        if seeded.row_count() == unseeded {
            return Err(format!("{name} inserts no row"));
        }
        let through = cut_to(set, up.version);
        migrate_with(opener, &through).await.map_err(failed)?;
        revert_with(opener, &through, before)
            .await
            .map_err(failed)?;
        let down = set
            .iter()
            .find(|m| m.version == up.version && m.migration_type.is_down_migration())
            .expect("every up file has its down file");
        let rows_compared = !marked_rows_not_restored(&down.sql);
        let changed = differing(&seeded, &snapshot(&mut conn).await, rows_compared);
        if !changed.is_empty() {
            return Err(format!(
                "migration {}: coming down did not restore {}",
                up.version,
                changed.join(", ")
            ));
        }
        migrate_with(opener, &through).await.map_err(failed)?;
        checked.push(Checked {
            version: up.version,
            rows_compared,
        });
        before = up.version;
    }
    let _ = conn.close().await;
    Ok(checked)
}

#[test]
fn the_tree_has_a_seed_for_every_migration_after_the_first() {
    check_seed_files(&MIGRATOR, &seeds_on_disk()).expect("seed files");
}

#[test]
fn a_missing_or_stray_seed_fails_naming_the_file() {
    let set = set_with(&[(2, "asset notes", "SELECT 1;", "SELECT 1;")]);
    let error = check_seed_files(&set, &Seeds::new()).expect_err("missing");
    assert_eq!(
        error,
        "add node/migrations/seeds/0002_asset_notes.seed.sql: every migration after the \
         first ships a seed"
    );
    let stray = Seeds::from([("0001_manifest.seed.sql".to_owned(), String::new())]);
    let error = check_seed_files(&set_with(&[]), &stray).expect_err("stray");
    assert_eq!(
        error,
        "node/migrations/seeds/0001_manifest.seed.sql names no migration after the first"
    );
}

#[test]
fn differing_names_each_changed_table() {
    let table = |schema: &str, rows: &str| Snapshot {
        schema: BTreeMap::from([("t".to_owned(), vec![schema.to_owned()])]),
        rows: BTreeMap::from([("t".to_owned(), rows.to_owned())]),
    };
    let before = table("column a", "{\"a\": 1}");
    assert!(differing(&before, &table("column a", "{\"a\": 1}"), true).is_empty());
    assert_eq!(differing(&before, &table("column a", ""), true), ["t"]);
    assert!(differing(&before, &table("column a", ""), false).is_empty());
    assert_eq!(differing(&before, &table("column b", ""), false), ["t"]);
    assert_eq!(differing(&before, &Snapshot::default(), false), ["t"]);
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn every_migration_gives_back_its_seeded_rows() {
    let (_container, opener) = start().await;
    let checked = check_seeded(&opener, &MIGRATOR, &seeds_on_disk())
        .await
        .unwrap_or_else(|e| panic!("{e}"));
    for one in &checked {
        println!("{}", one.line());
    }
}

/// The seed every case below loads at version 1: a row whose `created_at`
/// is not the default, so a re-added column cannot hide its loss.
const SEED: &str = "INSERT INTO manifest_asset (symbol, created_at) \
                    VALUES ('ETH', '2026-01-01T00:00:00Z');";

const DROPS_UP: &str = "ALTER TABLE manifest_asset DROP COLUMN created_at;";
const DROPS_DOWN: &str =
    "ALTER TABLE manifest_asset ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT now();";
const DROPS_DOWN_MARKED: &str = "-- revert: rows not restored\n\
     ALTER TABLE manifest_asset ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT now();";

/// A fresh database in the container, and an opener on it.
async fn fresh(admin: &mut PgConnection, port: u16, name: &str) -> Opener {
    sqlx::raw_sql(&format!("CREATE DATABASE {name}"))
        .execute(&mut *admin)
        .await
        .expect("create a database");
    let port = port.to_string();
    Opener::load(super::db(&[
        (DB_HOST, "127.0.0.1"),
        (DB_PORT, port.as_str()),
        (DB_NAME, name),
        (DB_USER, "postgres"),
        (DB_PASSWORD, PASSWORD),
    ]))
    .await
}

/// The proof the check can fail, on a test-only migration 2 in a database
/// of its own per case.
#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn the_seeded_check_fails_a_down_file_that_loses_rows() {
    let (_container, opener) = start().await;
    let port = opener.db().port();
    let mut admin = db::connect(&opener).await.expect("connect");
    let seeds = |sql: &str| Seeds::from([("0002_probe.seed.sql".to_owned(), sql.to_owned())]);
    assert_eq!(
        DROPS_DOWN_MARKED,
        format!("{ROWS_NOT_RESTORED}\n{DROPS_DOWN}")
    );

    // A down file that restores everything passes, rows compared.
    let restores = set_with(&[(
        2,
        "probe",
        "ALTER TABLE manifest_asset ADD COLUMN note TEXT;",
        "ALTER TABLE manifest_asset DROP COLUMN note;",
    )]);
    let opener = fresh(&mut admin, port, "restores").await;
    let checked = check_seeded(&opener, &restores, &seeds(SEED)).await;
    let checked = checked.expect("restores");
    assert_eq!(
        checked,
        [Checked {
            version: 2,
            rows_compared: true,
        }]
    );
    assert_eq!(checked[0].line(), "migration 2: schema and rows restored");

    // One that drops a column's data, unmarked, fails naming the table.
    let loses = set_with(&[(2, "probe", DROPS_UP, DROPS_DOWN)]);
    let opener = fresh(&mut admin, port, "loses").await;
    let error = check_seeded(&opener, &loses, &seeds(SEED)).await;
    assert_eq!(
        error.expect_err("loses"),
        "migration 2: coming down did not restore manifest_asset"
    );

    // The same down file marked passes on the schema, and says so.
    let declared = set_with(&[(2, "probe", DROPS_UP, DROPS_DOWN_MARKED)]);
    let opener = fresh(&mut admin, port, "declared").await;
    let checked = check_seeded(&opener, &declared, &seeds(SEED)).await;
    let checked = checked.expect("marked");
    assert_eq!(
        checked,
        [Checked {
            version: 2,
            rows_compared: false,
        }]
    );
    assert!(
        checked[0]
            .line()
            .ends_with("rows not compared, its down file is marked `-- revert: rows not restored`"),
        "{}",
        checked[0].line()
    );

    // A seed that inserts no row fails, naming it.
    let opener = fresh(&mut admin, port, "empty_seed").await;
    let error = check_seeded(&opener, &restores, &seeds("SELECT 1;")).await;
    assert_eq!(
        error.expect_err("empty seed"),
        "0002_probe.seed.sql inserts no row"
    );

    // A type widened and never narrowed back fails on its modifier alone:
    // the values are unchanged, and so is the type's name.
    let widens = set_with(&[
        (
            2,
            "probe",
            "ALTER TABLE manifest_asset ADD COLUMN note VARCHAR(32);",
            "ALTER TABLE manifest_asset DROP COLUMN note;",
        ),
        (
            3,
            "widen",
            "ALTER TABLE manifest_asset ALTER COLUMN note TYPE VARCHAR(64);",
            "SELECT 1;",
        ),
    ]);
    let both = Seeds::from([
        ("0002_probe.seed.sql".to_owned(), SEED.to_owned()),
        (
            "0003_widen.seed.sql".to_owned(),
            "INSERT INTO manifest_asset (symbol, note) VALUES ('USDC', 'stable');".to_owned(),
        ),
    ]);
    let opener = fresh(&mut admin, port, "widens").await;
    let error = check_seeded(&opener, &widens, &both).await;
    assert_eq!(
        error.expect_err("widens"),
        "migration 3: coming down did not restore manifest_asset"
    );

    // A trigger the down file leaves behind fails too.
    let triggers = set_with(&[(
        2,
        "probe",
        "CREATE FUNCTION probe_noop() RETURNS trigger LANGUAGE plpgsql \
         AS $$ BEGIN RETURN NEW; END $$; \
         CREATE TRIGGER probe_noop BEFORE INSERT ON manifest_asset \
         FOR EACH ROW EXECUTE FUNCTION probe_noop();",
        "SELECT 1;",
    )]);
    let opener = fresh(&mut admin, port, "triggers").await;
    let error = check_seeded(&opener, &triggers, &seeds(SEED)).await;
    assert_eq!(
        error.expect_err("triggers"),
        "migration 2: coming down did not restore manifest_asset"
    );
    admin.close().await.expect("close");
}
