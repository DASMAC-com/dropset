//! Every admin command end to end against a local validator, signed through
//! a throwaway SSH agent. Ignored by a plain `cargo test`: it needs the
//! validator and the program build. `make admin-localnet-test` runs it.

mod common;

use common::World;
use dropset_admin::admin_set::{AddAdmin, RemoveAdmin};
use dropset_admin::cancel_quote::CancelQuote;
use dropset_admin::create_market::CreateMarket;
use dropset_admin::create_vault::CreateVault;
use dropset_admin::log::SendLog;
use dropset_admin::open_vault::OpenVault;
use dropset_admin::shell::{run, Io, Outcome, Pacing};
use dropset_admin::vault_admin::{FreezeVault, SetLeaderShare};
use dropset_sdk::cluster::Deployment;
use solana_keypair::Keypair;
use solana_signer::Signer;

/// Run `op` against `world` through the agent-served `signers`, typing
/// `typed` at the prompt; returns the outcome and everything printed.
fn drive(
    world: &World,
    op: &dyn dropset_admin::shell::Operation,
    roles: &[&solana_keypair::Keypair],
    typed: &str,
) -> (anyhow::Result<Outcome>, String) {
    let config = world.config();
    let keys: Vec<_> = roles
        .iter()
        .map(|k| {
            world
                .agent
                .signer(&k.pubkey())
                .expect("the agent serves the key")
        })
        .collect();
    let signers: Vec<&dyn Signer> = keys.iter().map(|k| k as &dyn Signer).collect();
    let log = SendLog::open(&config.log, config.cluster).unwrap();
    let mut input = typed.as_bytes();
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
    (outcome, String::from_utf8(out).unwrap())
}

#[test]
#[ignore = "needs solana-test-validator, ssh-agent and `make program`"]
fn cancel_quote_zeroes_the_ladder_through_the_ssh_agent() {
    let world = World::up().expect("the localnet comes up");
    let (_, before) = world.read_vault().unwrap();
    assert_ne!(
        before.profile.size_bps_sums(),
        (0, 0),
        "the harness quotes a ladder"
    );
    let quote_balance = world.net.client.get_balance(&world.quote.pubkey()).unwrap();
    let admin_balance = world.net.client.get_balance(&world.admin.pubkey()).unwrap();
    let leader_balance = world
        .net
        .client
        .get_balance(&world.leader.pubkey())
        .unwrap();

    let op = CancelQuote { vault: world.vault };
    let (outcome, out) = drive(&world, &op, &[&world.quote], "yes\n");
    let Ok(Outcome::Confirmed(sigs)) = outcome else {
        panic!("{outcome:?}\n{out}");
    };
    assert_eq!(sigs.len(), 1, "{out}");

    let (_, after) = world.read_vault().unwrap();
    assert_eq!(after.profile.size_bps_sums(), (0, 0));
    assert!(bytemuck::bytes_of(&after.profile).iter().all(|b| *b == 0));
    // The quote key paid; neither the admin nor the leader was touched.
    let paid = world.net.client.get_balance(&world.quote.pubkey()).unwrap();
    assert_eq!(
        quote_balance - paid,
        5_000,
        "the quote key pays one signature"
    );
    assert_eq!(
        world.net.client.get_balance(&world.admin.pubkey()).unwrap(),
        admin_balance
    );
    assert_eq!(
        world
            .net
            .client
            .get_balance(&world.leader.pubkey())
            .unwrap(),
        leader_balance
    );
    let log = std::fs::read_to_string(&world.log).unwrap();
    assert!(log.contains(&format!("signature={}", sigs[0])), "{log}");
    assert!(log.contains("status=confirmed"), "{log}");

    // A re-run re-reads and refuses: the work is done.
    let (again, out) = drive(&world, &op, &[&world.quote], "yes\n");
    let refusal = format!("{:#}", again.unwrap_err());
    assert!(refusal.contains("already zero"), "{refusal}\n{out}");
}

/// The refusal a run ended in, as text.
fn refused(outcome: anyhow::Result<Outcome>, out: &str) -> String {
    match outcome {
        Err(e) => format!("{e:#}"),
        Ok(o) => panic!("sent, not refused: {o:?}\n{out}"),
    }
}

/// The signatures of a run that confirmed every transaction.
fn confirmed(outcome: anyhow::Result<Outcome>, out: &str) -> Vec<solana_signature::Signature> {
    match outcome {
        Ok(Outcome::Confirmed(sigs)) => sigs,
        other => panic!("{other:?}\n{out}"),
    }
}

#[test]
#[ignore = "needs solana-test-validator, ssh-agent and `make program`"]
fn create_market_creates_the_pair_signed_and_paid_by_the_admin() {
    let world = World::up().expect("the localnet comes up");
    let base_mint = common::create_mint(&world.net, &world.admin).unwrap();
    let quote_mint = common::create_mint(&world.net, &world.admin).unwrap();
    let market = dropset_admin::builders::market_pda(
        dropset_admin::cluster::Cluster::Localnet,
        &base_mint,
        &quote_mint,
    );
    let op = CreateMarket {
        base_mint,
        quote_mint,
    };
    let (leader, quote) = (world.balance(&world.leader), world.balance(&world.quote));
    let (outcome, out) = drive(&world, &op, &[&world.admin], "yes\n");
    assert_eq!(confirmed(outcome, &out).len(), 1);
    let account = world.net.client.get_account(&market).unwrap();
    assert_eq!(account.owner, Deployment::Localnet.program_id());
    assert_eq!(
        (world.balance(&world.leader), world.balance(&world.quote)),
        (leader, quote),
        "only the admin key pays"
    );
    let (again, out) = drive(&world, &op, &[&world.admin], "yes\n");
    assert!(refused(again, &out).contains("already exists"));
}

#[test]
#[ignore = "needs solana-test-validator, ssh-agent and `make program`"]
fn create_vault_seats_the_leader_with_outside_deposits_closed() {
    let world = World::up().expect("the localnet comes up");
    let leader = Keypair::new().pubkey();
    let quote = Keypair::new().pubkey();
    let op = CreateVault {
        name: "SECOND".into(),
        leader,
        quote_authority: quote,
        perf_fee_ppm: 25_000,
    };
    // The configured leader and quote keys play no part: the admin alone pays.
    let (leader_balance, quote_balance) =
        (world.balance(&world.leader), world.balance(&world.quote));
    let (outcome, out) = drive(&world, &op, &[&world.admin], "yes\n");
    assert_eq!(confirmed(outcome, &out).len(), 1);
    let vault = world.read_vault_seq(2).expect("vault #2 exists");
    assert_eq!(vault.leader, leader.to_bytes());
    assert_eq!(vault.quote_authority, quote.to_bytes());
    assert_eq!(vault.perf_fee_rate.get(), 25_000);
    assert_eq!(&vault.name[..6], b"SECOND");
    assert_eq!(
        (
            vault.allow_outside_depositors,
            vault.outside_deposits_approved
        ),
        (0, 0)
    );
    assert_eq!(
        (world.balance(&world.leader), world.balance(&world.quote)),
        (leader_balance, quote_balance)
    );
    // The leader now leads a vault here, so the same create refuses.
    let (again, out) = drive(&world, &op, &[&world.admin], "yes\n");
    assert!(refused(again, &out).contains("already leads vault #2"));
}

#[test]
#[ignore = "needs solana-test-validator, ssh-agent and `make program`"]
fn open_vault_rerun_after_a_failed_second_half_sends_only_the_admin_half() {
    let world = World::up().expect("the localnet comes up");
    let op = OpenVault { vault: world.vault };
    let (leader, admin) = (world.balance(&world.leader), world.balance(&world.admin));

    // The admin key is not served this run: the leader's half confirms,
    // then the admin's stops before it is signed.
    let (outcome, out) = drive(&world, &op, &[&world.leader], "yes\n");
    let first = refused(outcome, &out);
    assert!(
        first.contains("transaction 2 of 2 not sent, 1 before it confirmed"),
        "{first}\n{out}"
    );
    let (_, vault) = world.read_vault().unwrap();
    assert_eq!(
        (
            vault.allow_outside_depositors,
            vault.outside_deposits_approved
        ),
        (1, 0)
    );
    assert_eq!(
        leader - world.balance(&world.leader),
        5_000,
        "the leader paid its half"
    );
    assert_eq!(world.balance(&world.admin), admin);

    let (outcome, out) = drive(&world, &op, &[&world.leader, &world.admin], "yes\n");
    assert_eq!(
        confirmed(outcome, &out).len(),
        1,
        "only the admin half: {out}"
    );
    assert!(out.contains("leader half: already set"), "{out}");
    let (_, vault) = world.read_vault().unwrap();
    assert_eq!(
        (
            vault.allow_outside_depositors,
            vault.outside_deposits_approved
        ),
        (1, 1)
    );
    assert_eq!(leader - world.balance(&world.leader), 5_000);
    assert_eq!(
        admin - world.balance(&world.admin),
        5_000,
        "the admin paid its half"
    );

    let (again, out) = drive(&world, &op, &[&world.leader, &world.admin], "yes\n");
    assert!(refused(again, &out).contains("already open"));
}

#[test]
#[ignore = "needs solana-test-validator, ssh-agent and `make program`"]
fn set_leader_share_then_freeze_vault_signed_by_the_admin_alone() {
    let world = World::up().expect("the localnet comes up");
    let (leader, quote) = (world.balance(&world.leader), world.balance(&world.quote));
    let share = SetLeaderShare {
        vault: world.vault,
        share_ppm: 100_000,
    };
    let (outcome, out) = drive(&world, &share, &[&world.admin], "yes\n");
    assert_eq!(confirmed(outcome, &out).len(), 1);
    let (_, vault) = world.read_vault().unwrap();
    assert_eq!(vault.min_leader_share.get(), 100_000);
    let (again, out) = drive(&world, &share, &[&world.admin], "yes\n");
    assert!(refused(again, &out).contains("already 100000 ppm"));

    let freeze = FreezeVault { vault: world.vault };
    let (outcome, out) = drive(&world, &freeze, &[&world.admin], "yes\n");
    assert!(out.contains("PERMANENT"), "{out}");
    assert_eq!(confirmed(outcome, &out).len(), 1);
    let (_, vault) = world.read_vault().unwrap();
    assert_eq!(vault.frozen, 1);
    assert_eq!(
        (world.balance(&world.leader), world.balance(&world.quote)),
        (leader, quote),
        "neither the leader nor the quote key is touched"
    );
    let (again, out) = drive(&world, &freeze, &[&world.admin], "yes\n");
    assert!(refused(again, &out).contains("already frozen"));
}

#[test]
#[ignore = "needs solana-test-validator, ssh-agent and `make program`"]
fn add_admin_then_remove_admin_and_the_configured_key_is_refused() {
    let world = World::up().expect("the localnet comes up");
    let added = Keypair::new().pubkey();
    let add = AddAdmin { address: added };
    let (outcome, out) = drive(&world, &add, &[&world.admin], "yes\n");
    assert_eq!(confirmed(outcome, &out).len(), 1);
    assert_eq!(world.admins(), vec![world.admin.pubkey(), added]);

    let remove = RemoveAdmin { address: added };
    let (outcome, out) = drive(&world, &remove, &[&world.admin], "yes\n");
    assert_eq!(confirmed(outcome, &out).len(), 1);
    assert_eq!(world.admins(), vec![world.admin.pubkey()]);

    let itself = RemoveAdmin {
        address: world.admin.pubkey(),
    };
    let (again, out) = drive(&world, &itself, &[&world.admin], "yes\n");
    assert!(refused(again, &out).contains("the configured admin key"));
}

#[test]
#[ignore = "needs ssh-agent"]
fn an_address_the_agent_does_not_serve_is_refused_before_any_plan() {
    let agent = common::TestAgent::start().expect("ssh-agent starts");
    let served = solana_keypair::Keypair::new();
    agent.add(&served).unwrap();
    assert!(agent.signer(&served.pubkey()).is_ok());
    let stranger = solana_keypair::Keypair::new().pubkey();
    let err = dropset_admin::keys::agent_key(stranger, "quote", Some(&agent.socket)).unwrap_err();
    let text = format!("{err:#}");
    assert!(
        text.contains("quote") && text.contains("not served"),
        "{text}"
    );
}
