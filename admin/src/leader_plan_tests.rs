//! The leader-signed commands' plans over the fake chain of
//! [`crate::plan_tests`]: each refusal the spec names, the signers and payer
//! of each transaction, and the bounds a deposit or withdraw prints.

use crate::builders::{vault_depositor_pda, Legs};
use crate::config::Config;
use crate::leader_vault::{CloseVault, LeaderDeposit, LeaderWithdraw};
use crate::plan_tests::{config, market, plan, refusal, refused_run, vault, Accounts, SEQ};
use crate::rotate::{RotateLeader, RotateQuote};
use crate::shell::Operation;
use dropset_sdk::layout::{Vault, ACCOUNT_DISCRIMINATOR_LEN};
use dropset_util::localnet::{SPL_TOKEN_PROGRAM_ID, SYSTEM_PROGRAM_ID};
use solana_pubkey::Pubkey;

/// The configured leader's config and its vault `#SEQ`, edited by `edit`.
fn led(edit: impl FnOnce(&mut Vault)) -> (Config, Vault) {
    let leader = Pubkey::new_unique();
    let config = config(Pubkey::new_unique(), leader);
    (config, vault(SEQ, leader, "LED", edit))
}

const BASE_MINT: Pubkey = Pubkey::new_from_array([1; 32]);
const QUOTE_MINT: Pubkey = Pubkey::new_from_array([2; 32]);

/// The market holding `vaults`, its header naming the two test mints, so the
/// leader's two token accounts are distinct.
fn chain(config: &Config, vaults: &[Vault]) -> Accounts {
    Accounts::new(config).with(config.market(), vec![market_data(vaults)])
}

fn market_data(vaults: &[Vault]) -> Vec<u8> {
    let mut data = market(vaults);
    let at = ACCOUNT_DISCRIMINATOR_LEN;
    data[at..at + 32].copy_from_slice(BASE_MINT.as_ref());
    data[at + 32..at + 64].copy_from_slice(QUOTE_MINT.as_ref());
    data
}

/// A seeded, leader-only vault: 1000 shares over 2,000,000 base and
/// 1,000,000 quote atoms.
fn seeded(v: &mut Vault) {
    v.total_shares = 1_000.into();
    v.leader_shares = 1_000.into();
    v.base_atoms = 2_000_000.into();
    v.quote_atoms = 1_000_000.into();
}

/// The fake market's legs, both SPL mints; its treasuries are zeroed.
fn legs() -> Legs {
    Legs {
        base_mint: BASE_MINT,
        base_token_program: SPL_TOKEN_PROGRAM_ID,
        base_treasury: Pubkey::default(),
        quote_mint: QUOTE_MINT,
        quote_token_program: SPL_TOKEN_PROGRAM_ID,
        quote_treasury: Pubkey::default(),
    }
}

fn with_mints(chain: Accounts) -> Accounts {
    chain
        .with_owned(BASE_MINT, SPL_TOKEN_PROGRAM_ID, vec![0; 82])
        .with_owned(QUOTE_MINT, SPL_TOKEN_PROGRAM_ID, vec![0; 82])
}

/// An SPL token account holding `amount`.
fn token_account(amount: u64) -> Vec<u8> {
    let mut data = vec![0u8; 165];
    data[64..72].copy_from_slice(&amount.to_le_bytes());
    data
}

#[test]
fn rotate_leader_needs_both_keys_and_the_old_leader_pays() {
    let (config, v) = led(|_| {});
    let new = Pubkey::new_unique();
    let op = RotateLeader {
        vault: SEQ,
        new_leader: new,
    };
    // Both keys are resolved to SSH agent keys before any plan is shown.
    assert_eq!(
        op.roles(&config),
        vec![("leader", config.leader), ("new leader", new)]
    );
    let chain = chain(&config, &[v]).with_balance(new, 0);
    let p = plan(&op, &config, &chain);
    assert!(p.permanent);
    assert_eq!(p.txs.len(), 1);
    assert_eq!(p.txs[0].payer(), config.leader);
    assert_eq!(p.txs[0].fee(), 10_000);
    let text = p.lines.join("\n");
    assert!(text.contains("holds no SOL"), "{text}");
    assert!(
        text.contains(&format!("leader {} -> {new}", config.leader)),
        "{text}"
    );
}

#[test]
fn rotate_leader_refuses_each_program_rule() {
    let new = Pubkey::new_unique();
    let rotate = |new_leader| RotateLeader {
        vault: SEQ,
        new_leader,
    };
    let (config, v) = led(|_| {});
    let plain = chain(&config, &[v]);
    for (to, want) in [
        (Pubkey::default(), "zero address"),
        (config.leader, "nothing to send"),
        (config.admin, "one address per role"),
        (config.quote, "one address per role"),
    ] {
        let text = refusal(&rotate(to), &config, &plain);
        assert!(text.contains(want), "{text}");
    }

    let (config, v) = led(|v| v.frozen = 1);
    let text = refusal(&rotate(new), &config, &chain(&config, &[v]));
    assert!(text.contains("frozen"), "{text}");

    // Another leader's vault is not this key's to rotate.
    let config = config_for_other();
    let text = refusal(&rotate(new), &config, &chain(&config, &[v]));
    assert!(text.contains("not the configured leader key"), "{text}");

    // One open vault per leader: an open one counts, as does a frozen closed
    // one; an unfrozen closed one does not.
    let (config, v) = led(|_| {});
    let open = vault(SEQ + 1, new, "OPEN", |_| {});
    let text = refusal(&rotate(new), &config, &chain(&config, &[v, open]));
    assert!(
        text.contains(&format!("already leads vault #{}", SEQ + 1)),
        "{text}"
    );
    let frozen_closed = vault(SEQ + 1, new, "GONE", |v| {
        v.frozen = 1;
        v.tombstoned = 1;
    });
    let text = refusal(&rotate(new), &config, &chain(&config, &[v, frozen_closed]));
    assert!(text.contains("one open vault per leader"), "{text}");
    let closed = vault(SEQ + 1, new, "DONE", |v| v.tombstoned = 1);
    plan(&rotate(new), &config, &chain(&config, &[v, closed]));

    // A depositor position the program owns refuses; lamports dusted onto
    // the address do not.
    let depositor = vault_depositor_pda(config.cluster, &config.market(), 0, &new);
    let owned = chain(&config, &[v]).with(depositor, vec![vec![1; 8]]);
    let text = refusal(&rotate(new), &config, &owned);
    assert!(text.contains("holds a depositor position"), "{text}");
    let dusted = chain(&config, &[v]).with_owned(depositor, SYSTEM_PROGRAM_ID, vec![]);
    plan(&rotate(new), &config, &dusted);
}

/// A config whose leader leads none of the test vaults.
fn config_for_other() -> Config {
    config(Pubkey::new_unique(), Pubkey::new_unique())
}

#[test]
fn rotate_quote_is_the_leaders_alone_and_refuses_a_no_op() {
    let (config, v) = led(|_| {});
    let new = Pubkey::new_unique();
    let op = RotateQuote {
        vault: SEQ,
        new_quote: new,
    };
    assert_eq!(op.roles(&config), vec![("leader", config.leader)]);
    let p = plan(&op, &config, &chain(&config, &[v]));
    assert!(!p.permanent);
    assert_eq!(p.txs[0].signers, vec![("leader", config.leader)]);
    assert!(p
        .lines
        .join("\n")
        .contains("the old quote key is not needed"));

    let same = RotateQuote {
        vault: SEQ,
        new_quote: Pubkey::new_from_array(v.quote_authority),
    };
    assert!(refusal(&same, &config, &chain(&config, &[v])).contains("already"));
    let zero = RotateQuote {
        vault: SEQ,
        new_quote: Pubkey::default(),
    };
    assert!(refusal(&zero, &config, &chain(&config, &[v])).contains("zero address"));
    for role in [config.leader, config.admin] {
        let shared = RotateQuote {
            vault: SEQ,
            new_quote: role,
        };
        let text = refusal(&shared, &config, &chain(&config, &[v]));
        assert!(text.contains("one address per role"), "{text}");
    }
    let other = config_for_other();
    assert!(refusal(&op, &other, &chain(&other, &[v])).contains("not the configured leader"));
}

#[test]
fn close_vault_is_permanent_and_refuses_a_closed_vault() {
    let (config, v) = led(|_| {});
    let op = CloseVault { vault: SEQ };
    let p = plan(&op, &config, &chain(&config, &[v]));
    assert!(p.permanent);
    assert_eq!(p.txs[0].signers, vec![("leader", config.leader)]);
    let (config, v) = led(|v| v.tombstoned = 1);
    assert!(refusal(&op, &config, &chain(&config, &[v])).contains("already closed"));
}

#[test]
fn leader_deposit_prints_its_bounds_and_refuses_a_short_token_account() {
    let (config, v) = led(seeded);
    let (base_ata, quote_ata) = legs().atas(&config.leader);
    let op = LeaderDeposit {
        vault: SEQ,
        quote_atoms: 10_000,
    };
    let funded = with_mints(chain(&config, &[v]))
        .with_owned(base_ata, SPL_TOKEN_PROGRAM_ID, token_account(20_200))
        .with_owned(quote_ata, SPL_TOKEN_PROGRAM_ID, token_account(10_000));
    let p = plan(&op, &config, &funded);
    let text = p.lines.join("\n");
    assert!(text.contains("exactly 10000 quote atoms"), "{text}");
    assert!(
        text.contains("20000 base atoms as read, at most 20200"),
        "{text}"
    );
    assert_eq!(p.txs[0].signers, vec![("leader", config.leader)]);

    // The base account is one atom short of the cap.
    let short = with_mints(chain(&config, &[v]))
        .with_owned(base_ata, SPL_TOKEN_PROGRAM_ID, token_account(20_199))
        .with_owned(quote_ata, SPL_TOKEN_PROGRAM_ID, token_account(10_000));
    let text = refusal(&op, &config, &short);
    assert!(
        text.contains("holds 20199 atoms, short of the 20200"),
        "{text}"
    );

    let (config, v) = led(|_| {});
    assert!(refusal(&op, &config, &with_mints(chain(&config, &[v]))).contains("unseeded"));
    let (config, v) = led(|v| {
        seeded(v);
        v.frozen = 1;
    });
    assert!(refusal(&op, &config, &with_mints(chain(&config, &[v]))).contains("no deposit"));
}

#[test]
fn leader_withdraw_creates_absent_token_accounts_and_keeps_the_floor() {
    let (config, v) = led(seeded);
    let op = LeaderWithdraw {
        vault: SEQ,
        percent: 50,
    };
    let p = plan(&op, &config, &with_mints(chain(&config, &[v])));
    let text = p.lines.join("\n");
    assert!(text.contains("-500 of the leader's 1000"), "{text}");
    assert!(text.contains("at least 990000 (min_base_out)"), "{text}");
    assert!(text.contains("at least 495000 (min_quote_out)"), "{text}");
    assert!(
        text.contains("creates the leader's base token account"),
        "{text}"
    );
    // The two idempotent creates, then the withdraw.
    assert_eq!(p.txs[0].instructions.len(), 3);
    assert_eq!(p.txs[0].payer(), config.leader);

    // Half the shares an outsider's, against a 60% floor: refused while
    // active, the old drain once closed.
    let shared = |v: &mut Vault| {
        seeded(v);
        v.leader_shares = 600.into();
        v.min_leader_share = 600_000.into();
    };
    let (config, v) = led(shared);
    let all = LeaderWithdraw {
        vault: SEQ,
        percent: 100,
    };
    let text = refusal(&all, &config, &with_mints(chain(&config, &[v])));
    assert!(text.contains("no withdraw fits; close it first"), "{text}");
    let (config, v) = led(|v| {
        shared(v);
        v.tombstoned = 1;
    });
    let p = plan(&all, &config, &with_mints(chain(&config, &[v])));
    assert!(p.lines.join("\n").contains("-600 of the leader's 600"));
}

#[test]
fn a_fill_between_the_plan_and_the_yes_refuses_a_deposit_or_withdraw() {
    // A swap moves the vault's inventory under the same vault number and
    // flags: the re-read sizes other bounds than the printed ones.
    let (config, v) = led(seeded);
    let mut filled = v;
    filled.base_atoms = 1_900_000.into();
    filled.quote_atoms = 1_050_000.into();
    let (base_ata, quote_ata) = legs().atas(&config.leader);
    let reads = || {
        with_mints(Accounts::new(&config).with(
            config.market(),
            vec![market_data(&[v]), market_data(&[filled])],
        ))
        .with_owned(base_ata, SPL_TOKEN_PROGRAM_ID, token_account(1_000_000))
        .with_owned(quote_ata, SPL_TOKEN_PROGRAM_ID, token_account(1_000_000))
    };
    let deposit = LeaderDeposit {
        vault: SEQ,
        quote_atoms: 10_000,
    };
    let withdraw = LeaderWithdraw {
        vault: SEQ,
        percent: 50,
    };
    for op in [&deposit as &dyn Operation, &withdraw] {
        let chain = reads();
        let text = refused_run(op, &config, &chain);
        assert!(text.contains("state changed since the plan"), "{text}");
        assert!(chain.sent.borrow().is_empty(), "nothing sent");
    }
}
