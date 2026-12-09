//! Every admin command end to end against a local validator, signed through
//! a throwaway SSH agent. Ignored by a plain `cargo test`: it needs the
//! validator and the program build. `make admin-localnet-test` runs it.

mod common;

use common::World;
use dropset_admin::cancel_quote::CancelQuote;
use dropset_admin::log::SendLog;
use dropset_admin::shell::{run, Io, Outcome, Pacing};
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
