//! The admin-signed commands' plans over a fake chain: each refusal the
//! spec names, the halves `open-vault` leaves out, and the vault number the
//! setters pin.

use crate::admin_set::{AddAdmin, RemoveAdmin};
use crate::builders::{freeze_vault_ix, registry_pda, set_min_leader_share_ix};
use crate::chain::{Chain, FreshAccount, Simulation, Status};
use crate::config::Config;
use crate::create_market::CreateMarket;
use crate::create_vault::CreateVault;
use crate::log::SendLog;
use crate::open_vault::OpenVault;
use crate::shell::{run, Io, Operation, Pacing, Plan, PlanError};
use crate::vault_admin::{FreezeVault, SetLeaderShare};
use anyhow::{anyhow, Result};
use dropset_sdk::accounts::{RegistryHeader, REGISTRY_HEADER_DISCRIMINATOR};
use dropset_sdk::layout::{MarketHeader, Vault, ACCOUNT_DISCRIMINATOR_LEN, VAULT_ALIGN};
use solana_message::Hash;
use solana_pubkey::Pubkey;
use solana_signature::Signature;
use solana_transaction::Transaction;
use std::cell::RefCell;
use std::collections::{HashMap, VecDeque};
use std::time::Duration;

const SEQ: u64 = 7;

fn config(admin: Pubkey, leader: Pubkey) -> Config {
    Config::parse(&format!(
        "cluster = \"localnet\"\nrpc_url = \"http://127.0.0.1:8899\"\n\
         base_mint = \"{}\"\nquote_mint = \"{}\"\nadmin = \"{admin}\"\nleader = \"{leader}\"\n\
         quote = \"{}\"\nlog = \"unused\"\n",
        Pubkey::new_unique(),
        Pubkey::new_unique(),
        Pubkey::new_unique(),
    ))
    .unwrap()
}

/// A registry holding `admins`, its vault cap 10.
fn registry(admins: &[Pubkey]) -> Vec<u8> {
    let mut data = vec![0u8; RegistryHeader::LEN];
    data[..8].copy_from_slice(&REGISTRY_HEADER_DISCRIMINATOR);
    data[88] = 10;
    data.extend((admins.len() as u32).to_le_bytes());
    for a in admins {
        data.extend(a.to_bytes());
    }
    data
}

/// A market slab holding `vaults` from sector 0 on.
fn market(vaults: &[Vault]) -> Vec<u8> {
    let len_at = ACCOUNT_DISCRIMINATOR_LEN + std::mem::size_of::<MarketHeader>();
    let start = (len_at + 4 + VAULT_ALIGN - 1) & !(VAULT_ALIGN - 1);
    let mut data = vec![0u8; start];
    data[len_at..len_at + 4].copy_from_slice(&(vaults.len() as u32).to_le_bytes());
    data.extend_from_slice(bytemuck::cast_slice(vaults));
    data
}

/// Vault `#seq` led by `leader`, named `name`.
fn vault(seq: u64, leader: Pubkey, name: &str, edit: impl FnOnce(&mut Vault)) -> Vault {
    let mut v = <Vault as bytemuck::Zeroable>::zeroed();
    v.leader = leader.to_bytes();
    v.quote_authority = Pubkey::new_unique().to_bytes();
    v.seq = seq.into();
    v.name[..name.len()].copy_from_slice(name.as_bytes());
    edit(&mut v);
    v
}

/// A chain of fixed accounts; an address with several entries plays them
/// out in order, its last repeating.
struct Accounts {
    owner: Pubkey,
    by_address: RefCell<HashMap<Pubkey, VecDeque<FreshAccount>>>,
    sent: RefCell<Vec<Transaction>>,
}

impl Accounts {
    fn new(config: &Config) -> Self {
        Self {
            owner: config.cluster.program_id(),
            by_address: RefCell::new(HashMap::new()),
            sent: RefCell::new(Vec::new()),
        }
    }

    fn with(self, address: Pubkey, reads: Vec<Vec<u8>>) -> Self {
        let owner = self.owner;
        self.by_address.borrow_mut().insert(
            address,
            reads
                .into_iter()
                .map(|data| FreshAccount { owner, data })
                .collect(),
        );
        self
    }

    fn standard(config: &Config, admins: &[Pubkey], vaults: &[Vault]) -> Self {
        Self::new(config)
            .with(registry_pda(config.cluster), vec![registry(admins)])
            .with(config.market(), vec![market(vaults)])
    }
}

impl Chain for Accounts {
    fn genesis_hash(&self) -> Result<String> {
        Ok("SomeFreshTestValidatorGenesis1111111111111".into())
    }
    fn account(&self, address: &Pubkey) -> Result<Option<FreshAccount>> {
        let mut map = self.by_address.borrow_mut();
        Ok(map.get_mut(address).map(|q| {
            if q.len() > 1 {
                q.pop_front().unwrap()
            } else {
                q[0].clone()
            }
        }))
    }
    fn balance(&self, _: &Pubkey) -> Result<u64> {
        Ok(1_000_000_000)
    }
    fn latest_blockhash(&self) -> Result<(Hash, u64)> {
        Ok((Hash::new_from_array([9; 32]), 100))
    }
    fn block_height(&self) -> Result<u64> {
        Ok(0)
    }
    fn simulate(&self, _: &Transaction) -> Result<Simulation> {
        Ok(Simulation::default())
    }
    fn send(&self, tx: &Transaction) -> Result<Signature> {
        self.sent.borrow_mut().push(tx.clone());
        Ok(tx.signatures[0])
    }
    fn status(&self, _: &Signature) -> Result<Status> {
        Err(anyhow!("no status in a plan test"))
    }
}

fn plan(op: &dyn Operation, config: &Config, chain: &Accounts) -> Plan {
    op.plan(config, chain).unwrap_or_else(|e| match e {
        PlanError::Read(e) | PlanError::Refused(e) => panic!("{e:#}"),
    })
}

fn refusal(op: &dyn Operation, config: &Config, chain: &Accounts) -> String {
    match op.plan(config, chain) {
        Err(PlanError::Refused(e)) => format!("{e:#}"),
        Err(PlanError::Read(e)) => panic!("a read failure, not a refusal: {e:#}"),
        Ok(_) => panic!("planned, not refused"),
    }
}

#[test]
fn remove_admin_refuses_the_configured_admin_key_itself() {
    let (admin, other) = (Pubkey::new_unique(), Pubkey::new_unique());
    let config = config(admin, Pubkey::new_unique());
    let chain = Accounts::standard(&config, &[admin, other], &[]);
    let why = refusal(&RemoveAdmin { address: admin }, &config, &chain);
    assert!(why.contains("the configured admin key"), "{why}");
}

#[test]
fn remove_admin_refuses_the_last_admin() {
    let (admin, last) = (Pubkey::new_unique(), Pubkey::new_unique());
    let config = config(admin, Pubkey::new_unique());
    let chain = Accounts::standard(&config, &[last], &[]);
    let why = refusal(&RemoveAdmin { address: last }, &config, &chain);
    assert!(why.contains("the last admin"), "{why}");
}

#[test]
fn remove_admin_plans_a_removal_and_refuses_a_stranger() {
    let (admin, other) = (Pubkey::new_unique(), Pubkey::new_unique());
    let config = config(admin, Pubkey::new_unique());
    let chain = Accounts::standard(&config, &[admin, other], &[]);
    let p = plan(&RemoveAdmin { address: other }, &config, &chain);
    assert_eq!(p.txs.len(), 1);
    assert_eq!(p.txs[0].signers, vec![("admin", admin)]);
    let stranger = Pubkey::new_unique();
    let why = refusal(&RemoveAdmin { address: stranger }, &config, &chain);
    assert!(why.contains("not an admin"), "{why}");
}

#[test]
fn add_admin_refuses_an_existing_admin_and_a_key_outside_the_set() {
    let (admin, other) = (Pubkey::new_unique(), Pubkey::new_unique());
    let config = config(admin, Pubkey::new_unique());
    let chain = Accounts::standard(&config, &[admin, other], &[]);
    let why = refusal(&AddAdmin { address: other }, &config, &chain);
    assert!(why.contains("already an admin"), "{why}");
    let outsider = Accounts::standard(&config, &[other], &[]);
    let why = refusal(
        &AddAdmin {
            address: Pubkey::new_unique(),
        },
        &config,
        &outsider,
    );
    assert!(why.contains("not in the registry's admin set"), "{why}");
}

#[test]
fn the_admin_setters_pin_the_vault_number_read_at_plan_time() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let free = <Vault as bytemuck::Zeroable>::zeroed();
    let v = vault(SEQ, Pubkey::new_unique(), "A", |_| {});
    let chain = Accounts::standard(&config, &[admin], &[free, v]);
    let freeze = plan(&FreezeVault { vault: SEQ }, &config, &chain);
    assert!(freeze.permanent);
    let pinned = freeze_vault_ix(config.cluster, &admin, &config.market(), 1, SEQ);
    assert_eq!(freeze.txs[0].instructions, vec![pinned]);
    let share = SetLeaderShare {
        vault: SEQ,
        share_ppm: 50_000,
    };
    let p = plan(&share, &config, &chain);
    assert!(!p.permanent);
    let pinned = set_min_leader_share_ix(config.cluster, &admin, &config.market(), 1, SEQ, 50_000);
    assert_eq!(p.txs[0].instructions, vec![pinned]);
}

#[test]
fn a_changed_vault_number_between_plan_and_yes_refuses_with_nothing_sent() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let leader = Pubkey::new_unique();
    // The re-read finds sector 0 reused: vault #SEQ closed, #SEQ+1 there.
    let chain = Accounts::new(&config)
        .with(registry_pda(config.cluster), vec![registry(&[admin])])
        .with(
            config.market(),
            vec![
                market(&[vault(SEQ, leader, "A", |_| {})]),
                market(&[vault(SEQ + 1, leader, "A", |_| {})]),
            ],
        );
    let dir = tempfile::tempdir().unwrap();
    let log = SendLog::open(&dir.path().join("admin.log"), config.cluster).unwrap();
    let mut input = "yes\n".as_bytes();
    let mut out = Vec::new();
    let mut io = Io {
        chain: &chain,
        signers: &[],
        input: &mut input,
        out: &mut out,
        log: &log,
        pacing: Pacing {
            retry_delay: Duration::ZERO,
            poll_interval: Duration::ZERO,
            confirm_timeout: Duration::ZERO,
        },
    };
    let err = run(&FreezeVault { vault: SEQ }, &config, &mut io).unwrap_err();
    let text = format!("{err:#}");
    assert!(
        text.contains("nothing sent") && text.contains("no vault #7"),
        "{text}"
    );
    assert!(chain.sent.borrow().is_empty());
}

#[test]
fn freeze_and_set_leader_share_refuse_work_already_done() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let frozen = vault(SEQ, Pubkey::new_unique(), "A", |v| {
        v.frozen = 1;
        v.min_leader_share = 40.into();
    });
    let chain = Accounts::standard(&config, &[admin], &[frozen]);
    let why = refusal(&FreezeVault { vault: SEQ }, &config, &chain);
    assert!(why.contains("already frozen"), "{why}");
    let same = SetLeaderShare {
        vault: SEQ,
        share_ppm: 40,
    };
    assert!(refusal(&same, &config, &chain).contains("already 40 ppm"));
    let over = SetLeaderShare {
        vault: SEQ,
        share_ppm: 1_000_001,
    };
    assert!(refusal(&over, &config, &chain).contains("over 100%"));
}

#[test]
fn open_vault_plans_only_the_missing_half() {
    let (admin, leader) = (Pubkey::new_unique(), Pubkey::new_unique());
    let config = config(admin, leader);
    let closed = vault(SEQ, leader, "A", |_| {});
    let chain = Accounts::standard(&config, &[admin], &[closed]);
    let both = plan(&OpenVault { vault: SEQ }, &config, &chain);
    let signers: Vec<_> = both.txs.iter().map(|t| t.signers.clone()).collect();
    assert_eq!(
        signers,
        vec![vec![("leader", leader)], vec![("admin", admin)]]
    );

    let half = vault(SEQ, leader, "A", |v| v.allow_outside_depositors = 1);
    let chain = Accounts::standard(&config, &[admin], &[half]);
    let rest = plan(&OpenVault { vault: SEQ }, &config, &chain);
    assert_eq!(rest.txs.len(), 1);
    assert_eq!(rest.txs[0].signers, vec![("admin", admin)]);

    let open = vault(SEQ, leader, "A", |v| {
        v.allow_outside_depositors = 1;
        v.outside_deposits_approved = 1;
    });
    let chain = Accounts::standard(&config, &[admin], &[open]);
    let why = refusal(&OpenVault { vault: SEQ }, &config, &chain);
    assert!(why.contains("already open"), "{why}");
}

#[test]
fn open_vault_refuses_another_leaders_vault_and_a_frozen_one() {
    let (admin, leader) = (Pubkey::new_unique(), Pubkey::new_unique());
    let config = config(admin, leader);
    let theirs = vault(SEQ, Pubkey::new_unique(), "A", |_| {});
    let chain = Accounts::standard(&config, &[admin], &[theirs]);
    let why = refusal(&OpenVault { vault: SEQ }, &config, &chain);
    assert!(why.contains("not the configured leader key"), "{why}");
    let frozen = vault(SEQ, leader, "A", |v| v.frozen = 1);
    let chain = Accounts::standard(&config, &[admin], &[frozen]);
    let why = refusal(&OpenVault { vault: SEQ }, &config, &chain);
    assert!(why.contains("frozen or closed"), "{why}");
}

#[test]
fn create_vault_refuses_a_seated_leader_a_taken_name_and_a_bad_fee() {
    let (admin, leader) = (Pubkey::new_unique(), Pubkey::new_unique());
    let config = config(admin, leader);
    let new = |leader: Pubkey, name: &str, fee: u32| CreateVault {
        name: name.into(),
        leader,
        quote_authority: Pubkey::new_unique(),
        perf_fee_ppm: fee,
    };
    let seated = vault(SEQ, leader, "Desk", |_| {});
    let chain = Accounts::standard(&config, &[admin], &[seated]);
    let why = refusal(&new(leader, "Other", 0), &config, &chain);
    assert!(why.contains("already leads vault #7"), "{why}");
    let why = refusal(&new(Pubkey::new_unique(), "dESK", 0), &config, &chain);
    assert!(why.contains("is taken by vault #7"), "{why}");
    let why = refusal(
        &new(Pubkey::new_unique(), "Fresh", 1_000_001),
        &config,
        &chain,
    );
    assert!(why.contains("over 100%"), "{why}");
    let why = refusal(&new(Pubkey::new_unique(), "", 0), &config, &chain);
    assert!(why.contains("printable ASCII"), "{why}");

    // A closed vault frees its leader; the plan names the next vault number.
    let closed = vault(SEQ, leader, "", |v| v.tombstoned = 1);
    let chain = Accounts::standard(&config, &[admin], &[closed]);
    let p = plan(&new(leader, "Desk", 2_000), &config, &chain);
    assert_eq!(p.txs[0].signers, vec![("admin", admin)]);
    assert!(
        p.lines.iter().any(|l| l.contains("vault #1 `Desk`")),
        "{:?}",
        p.lines
    );
}

#[test]
fn create_market_refuses_an_existing_market() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let chain = Accounts::standard(&config, &[admin], &[]);
    let op = CreateMarket {
        base_mint: config.base_mint,
        quote_mint: config.quote_mint,
    };
    let why = refusal(&op, &config, &chain);
    assert!(why.contains("already exists"), "{why}");
}
