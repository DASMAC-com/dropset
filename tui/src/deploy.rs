//! The deploy action: build the program and publish it to the localnet.
//!
//! Build goes through the repo's `make program` target rather than raw
//! `anchor` calls, so it inherits the toolchain pre-flight
//! (`check-toolchain`) and the program-keypair materialization
//! (`keys/AAAA.json` → `target/deploy/dropset-keypair.json`) — the latter
//! is what pins the deployed program id to [`dropset_sdk::DROPSET_ID`].
//! Then `solana program deploy` publishes the `.so` with the wallet as both
//! payer and upgrade authority — the `init` handler requires payer ==
//! upgrade authority, so deploy and init must use the same key.

use crate::chain;
use crate::job::{self, Logger};
use anyhow::{Context, Result};
use solana_native_token::LAMPORTS_PER_SOL;
use solana_pubkey::Pubkey;
use std::path::{Path, PathBuf};
use std::process::Command;

/// Deploy funds airdropped to the wallet before publishing — comfortably
/// covers program-account rent plus fees on localnet.
const DEPLOY_AIRDROP_SOL: u64 = 1_000;

/// Build the program and deploy it to `rpc_url`, signed by the wallet at
/// `wallet_path` (also the upgrade authority). Streams build + deploy
/// output into the log.
pub fn deploy_program(
    log: &Logger,
    repo_root: &Path,
    rpc_url: &str,
    wallet_path: &str,
    wallet_pubkey: &Pubkey,
) -> Result<String> {
    let client = chain::rpc(rpc_url);
    log.log("Airdropping deploy funds to the wallet…");
    chain::airdrop(
        &client,
        wallet_pubkey,
        DEPLOY_AIRDROP_SOL * LAMPORTS_PER_SOL,
    )
    .context("fund wallet for deploy")?;

    // Materialize the program keypair from its committed source so anchor
    // build's program-id check sees keypair == declare_id! (keys/AAAA.json
    // is canonical; target/deploy/ is a pure build artifact). Staged in a set
    // CARGO_TARGET_DIR's deploy/ too, where anchor then looks — the same as
    // the Makefile's `program-keypair`.
    let deploy_dir = repo_root.join("target/deploy");
    for dir in [
        deploy_dir.clone(),
        cargo_target_dir(repo_root).join("deploy"),
    ] {
        std::fs::create_dir_all(&dir).with_context(|| format!("create {}", dir.display()))?;
        std::fs::copy(
            repo_root.join("keys/AAAA.json"),
            dir.join("dropset-keypair.json"),
        )
        .with_context(|| format!("stage program keypair in {}", dir.display()))?;
    }

    let mut sync = Command::new("anchor");
    sync.args(["keys", "sync"]).current_dir(repo_root);
    job::run_streaming(log, "anchor keys sync", sync)?;

    // `--no-idl` skips IDL generation, which builds and runs the test suite
    // to extract the IDL. Deploy only needs the `.so`, and the IDL is
    // already checked in (sdk/idl/dropset.json). `SBF_OUT_PATH` (read by
    // cargo build-sbf) keeps the `.so` in this worktree whatever the target
    // dir, as the Makefile's export does. The hash switch the cargo pool no
    // longer exports is dropped, as `programs/dropset/release/sbf_build.py`
    // drops it for `make tui-prebuild`: a tab opened before its export was
    // removed still carries it, as does one that sets it by hand, and its
    // value still changes the `.so`'s bytes on the platform tools' cargo, so
    // a deploy must never build with it set.
    let mut build = Command::new("anchor");
    build
        .args(["build", "--no-idl"])
        .env("SBF_OUT_PATH", &deploy_dir)
        .env_remove("__CARGO_DEFAULT_LIB_METADATA")
        .current_dir(repo_root);
    job::run_streaming(log, "anchor build --no-idl", build)?;

    let so: PathBuf = deploy_dir.join("dropset.so");
    let mut deploy = Command::new("solana");
    deploy
        .args(["program", "deploy"])
        .arg(&so)
        .arg("--program-id")
        .arg(deploy_dir.join("dropset-keypair.json"))
        .arg("--keypair")
        .arg(wallet_path)
        .arg("--url")
        .arg(rpc_url)
        .arg("--upgrade-authority")
        .arg(wallet_path)
        .current_dir(repo_root);
    job::run_streaming(log, "solana program deploy", deploy)?;

    log.accounts_changed();
    Ok("Program deployed".into())
}

/// Where cargo writes this workspace's final artifacts: a set
/// `CARGO_TARGET_DIR` (a relative value is taken against `repo_root`), else
/// `target/`. The cargo pool shares only the build dir, so it is normally
/// `target/`.
fn cargo_target_dir(repo_root: &Path) -> PathBuf {
    match std::env::var_os("CARGO_TARGET_DIR") {
        Some(dir) if !dir.is_empty() => repo_root.join(dir),
        _ => repo_root.join("target"),
    }
}
