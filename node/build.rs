//! Rebuilds the node when a migration is added or changed: SQLx's
//! `migrate!` macro embeds `migrations/` at compile time but does not tell
//! cargo to watch it.

fn main() {
    println!("cargo:rerun-if-changed=migrations");
}
