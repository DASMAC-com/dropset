//! Every create, the harness's and the admin tool's, funds its account to
//! exactly the rent minimum, against a real local validator's rent check
//! rather than the in-process VM's. Ignored by a plain `cargo test`: it
//! needs the validator and the program build. `make admin-rent-test` runs
//! it.

mod common;

use common::World;
use dropset_admin::create_market::CreateMarket;
use dropset_admin::create_vault::CreateVault;
use dropset_admin::log::SendLog;
use dropset_admin::shell::{run, Io, Outcome, Pacing};
use dropset_sdk::cluster::{registry_pda, Deployment};
use solana_keypair::Keypair;
use solana_pubkey::Pubkey;
use solana_signer::Signer;
use std::process::Command;

/// The per-byte rate the validator must report before anything is created:
/// the local validator's own genesis rate, which it offers no flag to
/// change. Mainnet's is lower; the creates fund from the Rent sysvar, so
/// exactness holds at either, and this pin moves with the validator.
const PINNED_LAMPORTS_PER_BYTE: u64 = 6_960;
/// The account overhead the rent minimum charges for beside the data.
const ACCOUNT_STORAGE_OVERHEAD: u64 = 128;

/// The two upgrade-path gates whose status on the running validator is
/// printed, never asserted: a test validator activates every feature its
/// release knows at genesis, so either can differ from mainnet's.
const UPGRADE_PATH_FEATURES: [(&str, &str); 2] = [
    (
        "SIMD-0433, Loader V3 Set Program Data to ELF Length",
        "EhisBfVtGvEA8bVCVN5VMaYEaX6iTfoUrmcDi8LY7Kxy",
    ),
    (
        "SIMD-0685, Loader V3 Remove ExtendProgram",
        "646WmqJeuJ8HTPyt7dZ6nVsYPGm2ZtF7gC6K9WWdFtMY",
    ),
];

/// Print what the running validator itself reports: its version, the rent
/// for 0 bytes and the upgrade-path gates' statuses.
fn print_validator_facts(rpc_url: &str) {
    let ask = |what: &str, args: &[&str]| {
        let out = Command::new("solana")
            .args(["--url", rpc_url])
            .args(args)
            .output()
            .expect("run the solana CLI");
        println!(
            "validator: {what}\n{}{}",
            String::from_utf8_lossy(&out.stdout),
            String::from_utf8_lossy(&out.stderr)
        );
    };
    ask("version", &["cluster-version"]);
    ask("rent for 0 bytes", &["rent", "0", "--lamports"]);
    for (what, id) in UPGRADE_PATH_FEATURES {
        ask(what, &["feature", "status", id]);
    }
}

/// `account` holds exactly the RPC's rent minimum for its data size.
fn assert_exactly_rent_exempt(world: &World, what: &str, account: &Pubkey) {
    let held = world.net.client.get_account(account).unwrap();
    let minimum = world
        .net
        .client
        .get_minimum_balance_for_rent_exemption(held.data.len())
        .unwrap();
    assert_eq!(
        held.lamports,
        minimum,
        "{what} ({} bytes) holds {} lamports, the minimum is {minimum}",
        held.data.len(),
        held.lamports
    );
}

/// Run `op` through the admin key, answering yes, and expect it confirmed.
fn drive(world: &World, op: &dyn dropset_admin::shell::Operation) {
    let config = world.config();
    let key = world.agent.signer(&world.admin.pubkey()).unwrap();
    let signers: Vec<&dyn Signer> = vec![&key];
    let log = SendLog::open(&config.log, config.cluster).unwrap();
    let mut input = "yes\n".as_bytes();
    let mut out = Vec::new();
    let mut io = Io {
        chain: &world.net.client,
        signers: &signers,
        input: &mut input,
        out: &mut out,
        log: &log,
        pacing: Pacing::default(),
    };
    let outcome = run(op, &config, &mut io);
    let out = String::from_utf8(out).unwrap();
    assert!(
        matches!(outcome, Ok(Outcome::Confirmed(_))),
        "{outcome:?}\n{out}"
    );
}

#[test]
#[ignore = "needs solana-test-validator, ssh-agent and `make program`"]
fn every_create_funds_exactly_the_rent_minimum() {
    // The rate is checked before anything is created. The harness then
    // sends the registry, market and vault creates with no top-up; a create
    // the validator's rent check refused fails here.
    let world = World::up_checked(|net| {
        print_validator_facts(&net.rpc_url);
        let overhead = net.client.get_minimum_balance_for_rent_exemption(0)?;
        anyhow::ensure!(
            overhead == PINNED_LAMPORTS_PER_BYTE * ACCOUNT_STORAGE_OVERHEAD,
            "the validator reports {overhead} lamports for 0 bytes, not the pinned rate's"
        );
        Ok(())
    })
    .expect("the localnet comes up at the pinned rate");

    let registry = registry_pda(&Deployment::Localnet.program_id()).0;
    assert_exactly_rent_exempt(&world, "the registry", &registry);
    assert_exactly_rent_exempt(&world, "the market with one vault", &world.market);

    // The admin tool's own creates: a market on a fresh pair, then a
    // second vault, which grows the harness's market.
    let base_mint = common::create_mint(&world.net, &world.admin).unwrap();
    let quote_mint = common::create_mint(&world.net, &world.admin).unwrap();
    drive(
        &world,
        &CreateMarket {
            base_mint,
            quote_mint,
        },
    );
    let market = dropset_admin::builders::market_pda(
        dropset_admin::cluster::Cluster::Localnet,
        &base_mint,
        &quote_mint,
    );
    assert_exactly_rent_exempt(&world, "a market the admin tool created", &market);

    let size = |account: &Pubkey| world.net.client.get_account(account).unwrap().data.len();
    let before = size(&world.market);
    drive(
        &world,
        &CreateVault {
            name: "SECOND".into(),
            leader: Keypair::new().pubkey(),
            quote_authority: Keypair::new().pubkey(),
            perf_fee_ppm: 0,
        },
    );
    assert!(world.read_vault_seq(2).is_some(), "vault #2 exists");
    assert!(size(&world.market) > before, "vault #2 grew the market");
    assert_exactly_rent_exempt(&world, "the market grown by a vault", &world.market);
    assert_exactly_rent_exempt(&world, "the registry after the creates", &registry);
}
