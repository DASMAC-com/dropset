//! The two-site rule: a secret is unwrapped only in `secrets/endpoint.rs`
//! (connecting) and `secrets/sign.rs` (signing). This test reads every `.rs`
//! file under `node/src` and fails if the unwrap's method or trait name
//! appears anywhere else, and fails if an allowed file no longer contains
//! it, so the allowed list cannot rot. It matches text: a tripwire for
//! honest mistakes, with the canary test and review behind it.

use std::fs;
use std::path::{Path, PathBuf};

/// The names of the unwrap. The trait's name closes the obvious route
/// around the method's.
const UNWRAP: [&str; 2] = ["expose_secret", "ExposeSecret"];

/// The two sites, relative to `node/src`.
const SITES: [&str; 2] = ["secrets/endpoint.rs", "secrets/sign.rs"];

/// Sites allowed but not yet required to unwrap. `sign.rs` holds no signing
/// function until the signing task lands; that task removes this entry.
const PENDING: [&str; 1] = ["secrets/sign.rs"];

fn rust_files(dir: &Path, out: &mut Vec<PathBuf>) {
    for entry in fs::read_dir(dir).expect("read a source directory") {
        let path = entry.expect("read a directory entry").path();
        if path.is_dir() {
            rust_files(&path, out);
        } else if path.extension().is_some_and(|ext| ext == "rs") {
            out.push(path);
        }
    }
}

#[test]
fn secrets_are_unwrapped_only_at_the_two_sites() {
    let src = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
    let sites: Vec<PathBuf> = SITES.iter().map(|site| src.join(site)).collect();
    let mut files = Vec::new();
    rust_files(&src, &mut files);

    let mut offenders = Vec::new();
    for file in &files {
        let text = fs::read_to_string(file).expect("read a source file");
        let names = UNWRAP.iter().any(|name| text.contains(name));
        let relative = file
            .strip_prefix(&src)
            .expect("under src")
            .to_string_lossy()
            .replace('\\', "/");
        let is_site = sites.contains(file);
        if names && !is_site {
            offenders.push(format!("{relative} unwraps a secret"));
        }
        let pending = PENDING.contains(&relative.as_str());
        if is_site && !names && !pending {
            offenders.push(format!("{relative} is a site and no longer unwraps"));
        }
        if names && pending {
            offenders.push(format!("{relative} now unwraps: remove it from PENDING"));
        }
    }
    for site in &sites {
        assert!(files.contains(site), "{} is missing", site.display());
    }
    assert!(
        offenders.is_empty(),
        "secrets are unwrapped only in {SITES:?}: {offenders:?}"
    );
}
