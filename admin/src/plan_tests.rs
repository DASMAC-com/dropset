//! The admin-signed commands' plans over a fake chain: each refusal the
//! spec names, the halves `open-vault` leaves out, and the vault number the
//! setters pin.

use crate::admin_set::{AddAdmin, RemoveAdmin};
use crate::builders::{
    freeze_vault_ix, registry_pda, set_max_vaults_per_market_ix, set_min_leader_share_ix,
    set_outside_deposits_approved_ix,
};
use crate::chain::{Chain, FreshAccount, Simulation, Status};
use crate::config::Config;
use crate::create_market::CreateMarket;
use crate::create_vault::CreateVault;
use crate::log::SendLog;
use crate::open_vault::OpenVault;
use crate::shell::{run, Io, Operation, Pacing, Plan, PlanError};
use crate::vault_admin::{FreezeVault, SetLeaderShare};
use crate::vault_cap::{SetVaultCap, MAX_VAULT_CAP};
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

pub(crate) const SEQ: u64 = 7;

pub(crate) fn config(admin: Pubkey, leader: Pubkey) -> Config {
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
pub(crate) fn market(vaults: &[Vault]) -> Vec<u8> {
    let len_at = ACCOUNT_DISCRIMINATOR_LEN + std::mem::size_of::<MarketHeader>();
    let start = (len_at + 4 + VAULT_ALIGN - 1) & !(VAULT_ALIGN - 1);
    let mut data = vec![0u8; start];
    data[len_at..len_at + 4].copy_from_slice(&(vaults.len() as u32).to_le_bytes());
    data.extend_from_slice(bytemuck::cast_slice(vaults));
    data
}

/// Vault `#seq` led by `leader`, named `name`.
pub(crate) fn vault(seq: u64, leader: Pubkey, name: &str, edit: impl FnOnce(&mut Vault)) -> Vault {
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
pub(crate) struct Accounts {
    owner: Pubkey,
    by_address: RefCell<HashMap<Pubkey, VecDeque<FreshAccount>>>,
    pub(crate) sent: RefCell<Vec<Transaction>>,
    /// Balances other than the default of one SOL.
    balances: HashMap<Pubkey, u64>,
}

impl Accounts {
    pub(crate) fn new(config: &Config) -> Self {
        Self {
            owner: config.cluster.program_id(),
            by_address: RefCell::new(HashMap::new()),
            sent: RefCell::new(Vec::new()),
            balances: HashMap::new(),
        }
    }

    pub(crate) fn with_balance(mut self, address: Pubkey, lamports: u64) -> Self {
        self.balances.insert(address, lamports);
        self
    }

    pub(crate) fn with(self, address: Pubkey, reads: Vec<Vec<u8>>) -> Self {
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

    pub(crate) fn with_owned(self, address: Pubkey, owner: Pubkey, data: Vec<u8>) -> Self {
        self.by_address
            .borrow_mut()
            .insert(address, [FreshAccount { owner, data }].into());
        self
    }

    pub(crate) fn standard(config: &Config, admins: &[Pubkey], vaults: &[Vault]) -> Self {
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
    fn balance(&self, address: &Pubkey) -> Result<u64> {
        Ok(self.balances.get(address).copied().unwrap_or(1_000_000_000))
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

pub(crate) fn plan(op: &dyn Operation, config: &Config, chain: &Accounts) -> Plan {
    op.plan(config, chain).unwrap_or_else(|e| match e {
        PlanError::Read(e) | PlanError::Refused(e) => panic!("{e:#}"),
    })
}

pub(crate) fn refusal(op: &dyn Operation, config: &Config, chain: &Accounts) -> String {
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
    let text = refused_run(&FreezeVault { vault: SEQ }, &config, &chain);
    assert!(
        text.contains("nothing sent") && text.contains("no vault #7"),
        "{text}"
    );
    assert!(chain.sent.borrow().is_empty());
}

/// Run `op` through the shell with a typed `yes` and no signers, returning
/// the error it stopped on.
pub(crate) fn refused_run(op: &dyn Operation, config: &Config, chain: &Accounts) -> String {
    let dir = tempfile::tempdir().unwrap();
    let log = SendLog::open(&dir.path().join("admin.log"), config.cluster).unwrap();
    let mut input = "yes\n".as_bytes();
    let mut out = Vec::new();
    let mut io = Io {
        chain,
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
    format!("{:#}", run(op, config, &mut io).unwrap_err())
}

#[test]
fn a_fingerprinted_field_changed_under_the_same_vault_number_refuses() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let leader = Pubkey::new_unique();
    // The re-read finds the same vault #SEQ with its floor changed.
    let chain = Accounts::new(&config)
        .with(registry_pda(config.cluster), vec![registry(&[admin])])
        .with(
            config.market(),
            vec![
                market(&[vault(SEQ, leader, "A", |_| {})]),
                market(&[vault(SEQ, leader, "A", |v| v.min_leader_share = 9.into())]),
            ],
        );
    let op = SetLeaderShare {
        vault: SEQ,
        share_ppm: 50_000,
    };
    let text = refused_run(&op, &config, &chain);
    assert!(text.contains("the state changed since the plan"), "{text}");
    assert!(chain.sent.borrow().is_empty());
}

#[test]
fn freeze_and_set_leader_share_refuse_work_already_done() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let frozen = vault(SEQ, Pubkey::new_unique(), "A", |v| v.frozen = 1);
    let chain = Accounts::standard(&config, &[admin], &[frozen]);
    let why = refusal(&FreezeVault { vault: SEQ }, &config, &chain);
    assert!(why.contains("already frozen"), "{why}");
    let share = |share_ppm| SetLeaderShare {
        vault: SEQ,
        share_ppm,
    };
    let why = refusal(&share(50), &config, &chain);
    assert!(why.contains("floor no longer applies"), "{why}");

    let live = vault(SEQ, Pubkey::new_unique(), "A", |v| {
        v.min_leader_share = 40.into()
    });
    let chain = Accounts::standard(&config, &[admin], &[live]);
    assert!(refusal(&share(40), &config, &chain).contains("already 40 ppm"));
    assert!(refusal(&share(1_000_001), &config, &chain).contains("over 100%"));
}

#[test]
fn freeze_vault_on_a_closed_vault_says_it_only_bars_the_leader_again() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let closed = vault(SEQ, Pubkey::new_unique(), "", |v| v.tombstoned = 1);
    let chain = Accounts::standard(&config, &[admin], &[closed]);
    let p = plan(&FreezeVault { vault: SEQ }, &config, &chain);
    assert!(p.permanent);
    assert!(
        p.lines
            .iter()
            .any(|l| l.contains("only effect is to bar its leader again")),
        "{:?}",
        p.lines
    );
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
    let pinned =
        set_outside_deposits_approved_ix(config.cluster, &admin, &config.market(), 0, SEQ, true);
    assert_eq!(rest.txs[0].instructions, vec![pinned]);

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

#[test]
fn create_market_refuses_a_non_mint_and_takes_a_prefunded_address_as_absent() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let (base, quote) = (Pubkey::new_unique(), Pubkey::new_unique());
    let market = crate::builders::market_pda(config.cluster, &base, &quote);
    let mut mint = vec![0u8; 82];
    mint[45] = 1;
    let token = dropset_util::localnet::SPL_TOKEN_PROGRAM_ID;
    let system = dropset_util::localnet::SYSTEM_PROGRAM_ID;
    let op = CreateMarket {
        base_mint: base,
        quote_mint: quote,
    };
    // The base "mint" is owned by the Dropset program, not a token program.
    let chain = Accounts::new(&config)
        .with(registry_pda(config.cluster), vec![registry(&[admin])])
        .with(base, vec![mint.clone()])
        .with_owned(quote, token, mint.clone());
    let why = refusal(&op, &config, &chain);
    assert!(
        why.contains("the base mint") && why.contains("not an initialized"),
        "{why}"
    );

    // Lamports sent to the market address ahead of the create: planned.
    let chain = Accounts::new(&config)
        .with(registry_pda(config.cluster), vec![registry(&[admin])])
        .with_owned(base, token, mint.clone())
        .with_owned(quote, token, mint.clone())
        .with_owned(market, system, Vec::new());
    assert_eq!(plan(&op, &config, &chain).txs.len(), 1);

    // An account some other program owns there is refused.
    let chain = Accounts::new(&config)
        .with(registry_pda(config.cluster), vec![registry(&[admin])])
        .with_owned(base, token, mint.clone())
        .with_owned(quote, token, mint)
        .with_owned(market, token, vec![1]);
    let why = refusal(&op, &config, &chain);
    assert!(why.contains("the create would fail"), "{why}");
}

#[test]
fn create_vault_refuses_a_market_at_the_registry_vault_cap() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let mut data = market(&[]);
    let mut header = <MarketHeader as bytemuck::Zeroable>::zeroed();
    header.active_count = 10.into();
    let at = ACCOUNT_DISCRIMINATOR_LEN;
    data[at..at + std::mem::size_of::<MarketHeader>()].copy_from_slice(bytemuck::bytes_of(&header));
    let chain = Accounts::new(&config)
        .with(registry_pda(config.cluster), vec![registry(&[admin])])
        .with(config.market(), vec![data]);
    let op = CreateVault {
        name: "Desk".into(),
        leader: Pubkey::new_unique(),
        quote_authority: Pubkey::new_unique(),
        perf_fee_ppm: 0,
    };
    let why = refusal(&op, &config, &chain);
    assert!(why.contains("the registry's cap of 10"), "{why}");
}

/// The standard chain with the market's active vault count set to `active`.
fn with_active_count(config: &Config, admin: Pubkey, active: u32) -> Accounts {
    let mut data = market(&[]);
    let mut header = <MarketHeader as bytemuck::Zeroable>::zeroed();
    header.active_count = active.into();
    let at = ACCOUNT_DISCRIMINATOR_LEN;
    data[at..at + std::mem::size_of::<MarketHeader>()].copy_from_slice(bytemuck::bytes_of(&header));
    Accounts::new(config)
        .with(registry_pda(config.cluster), vec![registry(&[admin])])
        .with(config.market(), vec![data])
}

#[test]
fn set_vault_cap_refuses_a_cap_the_program_rejects_and_an_unchanged_cap() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let chain = Accounts::standard(&config, &[admin], &[]);
    for cap in [0, MAX_VAULT_CAP + 1] {
        let why = refusal(&SetVaultCap { cap }, &config, &chain);
        assert!(why.contains("outside the program's 1 to 10"), "{why}");
    }
    // The fixture registry's cap is already 10.
    let why = refusal(&SetVaultCap { cap: 10 }, &config, &chain);
    assert!(why.contains("already 10"), "{why}");
    // A key outside the admin set is refused before the cap is compared.
    let stranger = self::config(Pubkey::new_unique(), Pubkey::new_unique());
    let chain = Accounts::standard(&stranger, &[admin], &[]);
    let why = refusal(&SetVaultCap { cap: 4 }, &stranger, &chain);
    assert!(why.contains("not in the registry's admin set"), "{why}");
}

#[test]
fn set_vault_cap_plans_the_current_cap_and_count_and_notes_a_cap_under_it() {
    let admin = Pubkey::new_unique();
    let config = config(admin, Pubkey::new_unique());
    let p = plan(
        &SetVaultCap { cap: 3 },
        &config,
        &with_active_count(&config, admin, 5),
    );
    let text = p.lines.join("\n");
    assert!(text.contains("vault cap 10"), "{text}");
    assert!(text.contains("5 active vault(s)"), "{text}");
    assert!(text.contains("stay open"), "{text}");
    assert_eq!(p.txs.len(), 1);
    assert_eq!(p.txs[0].signers, vec![("admin", admin)]);
    let ix = &p.txs[0].instructions[0];
    assert_eq!(ix, &set_max_vaults_per_market_ix(config.cluster, &admin, 3));
    assert_eq!(ix.data.last(), Some(&3));

    // At the cap the market is full, so the note stays; above it, it goes.
    let p = plan(
        &SetVaultCap { cap: 5 },
        &config,
        &with_active_count(&config, admin, 5),
    );
    assert!(p.lines.join("\n").contains("stay open"));
    let p = plan(
        &SetVaultCap { cap: 6 },
        &config,
        &with_active_count(&config, admin, 5),
    );
    assert!(!p.lines.join("\n").contains("stay open"));
}
