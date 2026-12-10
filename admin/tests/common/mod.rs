//! The localnet harness every admin command's end-to-end test stands on: a
//! local validator with the program preloaded as upgradeable under a test
//! authority, the registry and one market with one vault set up through the
//! SDK, and a throwaway `ssh-agent` holding generated test keys.
//!
//! The validator takes ports of its own, picked from the process id, so two
//! checkouts' runs (or a `make tui` on 8899) do not collide. Both children
//! are killed on drop, and their ledger and socket live in temp dirs.

#![allow(dead_code)]

use anyhow::{bail, Context, Result};
use dropset_admin::agent_signer::AgentSigner;
use dropset_admin::builders::{seed_leader_ix, Legs};
use dropset_admin::cluster::Cluster;
use dropset_admin::config::Config;
use dropset_sdk::cluster::{event_authority, market_pda, registry_pda, Deployment};
use dropset_sdk::instructions::{
    CreateMarket, CreateVault, CreateVaultInstructionArgs, Init, InitInstructionArgs,
};
use dropset_sdk::layout::LiquidityProfile;
use dropset_sdk::quoting::{profile_bytes, set_liquidity_profile_ix};
use dropset_util::localnet::{
    associated_token_address, create_ata_idempotent_ix, mint_to_ix, ATA_PROGRAM_ID,
    SPL_TOKEN_PROGRAM_ID, SYSTEM_PROGRAM_ID,
};
use solana_client::rpc_client::RpcClient;
use solana_instruction::{AccountMeta, Instruction};
use solana_keypair::Keypair;
use solana_loader_v3_interface::get_program_data_address;
use solana_pubkey::Pubkey;
use solana_signer::Signer;
use solana_transaction::Transaction;
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};
use tempfile::TempDir;

const DEPLOYMENT: Deployment = Deployment::Localnet;
/// SPL Token `Mint` size.
const MINT_LEN: usize = 82;
/// The program's `init` under-funds a slab against a real validator's
/// rent check, so each create is topped up in the same transaction, as the
/// cockpit's bootstrap does.
const RENT_TOPUP_LAMPORTS: u64 = 20_000_000;
const AIRDROP_LAMPORTS: u64 = 10_000_000_000;

/// A child process killed and reaped on drop.
struct Reaped(Child);

impl Drop for Reaped {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

/// A throwaway `ssh-agent` on its own socket, holding the keys given it.
pub struct TestAgent {
    _child: Reaped,
    _dir: TempDir,
    pub socket: PathBuf,
}

impl TestAgent {
    /// Start an agent in the foreground (`-D`) on a socket in a temp dir.
    pub fn start() -> Result<Self> {
        let dir = tempfile::Builder::new().prefix("admin-agent-").tempdir()?;
        let socket = dir.path().join("agent.sock");
        let child = Command::new("ssh-agent")
            .arg("-D")
            .arg("-a")
            .arg(&socket)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .context("spawn ssh-agent (is OpenSSH installed?)")?;
        let child = Reaped(child);
        let deadline = Instant::now() + Duration::from_secs(10);
        while UnixStream::connect(&socket).is_err() {
            if Instant::now() > deadline {
                bail!("ssh-agent did not open its socket");
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        Ok(Self {
            _child: child,
            _dir: dir,
            socket,
        })
    }

    /// Load `key` into the agent with the protocol's add-identity request
    /// (message type 17), so no key file is ever written.
    pub fn add(&self, key: &Keypair) -> Result<()> {
        fn put(out: &mut Vec<u8>, data: &[u8]) {
            out.extend_from_slice(&(data.len() as u32).to_be_bytes());
            out.extend_from_slice(data);
        }
        let mut body = vec![17u8];
        put(&mut body, b"ssh-ed25519");
        put(&mut body, key.pubkey().as_ref());
        // OpenSSH's Ed25519 private half: the 32-byte seed, then the public key.
        put(&mut body, &key.to_bytes());
        put(&mut body, b"admin test key");
        let mut framed = Vec::new();
        put(&mut framed, &body);
        let mut stream = UnixStream::connect(&self.socket)?;
        stream.write_all(&framed)?;
        let mut reply = [0u8; 5];
        stream.read_exact(&mut reply)?;
        if reply[4] != 6 {
            bail!("ssh-agent refused the test key (reply type {})", reply[4]);
        }
        Ok(())
    }

    /// Drop `key` from the agent (message type 18). A signer connected
    /// before this gets the agent's failure reply, as on a declined prompt.
    pub fn remove(&self, key: &Pubkey) -> Result<()> {
        fn put(out: &mut Vec<u8>, data: &[u8]) {
            out.extend_from_slice(&(data.len() as u32).to_be_bytes());
            out.extend_from_slice(data);
        }
        let mut blob = Vec::new();
        put(&mut blob, b"ssh-ed25519");
        put(&mut blob, key.as_ref());
        let mut body = vec![18u8];
        put(&mut body, &blob);
        let mut framed = Vec::new();
        put(&mut framed, &body);
        let mut stream = UnixStream::connect(&self.socket)?;
        stream.write_all(&framed)?;
        let mut reply = [0u8; 5];
        stream.read_exact(&mut reply)?;
        if reply[4] != 6 {
            bail!("ssh-agent did not remove the key (reply type {})", reply[4]);
        }
        Ok(())
    }

    /// The signer for `key`'s address through this agent.
    pub fn signer(&self, key: &Pubkey) -> Result<AgentSigner> {
        AgentSigner::connect(*key, Some(&self.socket))
    }
}

/// A local validator with the program preloaded.
pub struct Localnet {
    _child: Reaped,
    _ledger: TempDir,
    pub rpc_url: String,
    pub client: RpcClient,
}

impl Localnet {
    /// Start a validator on its own ports with `program` preloaded as
    /// upgradeable under `authority`, and wait until it answers.
    pub fn start(program: &Path, authority: &Pubkey) -> Result<Self> {
        if !program.exists() {
            bail!(
                "{} is missing — run `make program` first",
                program.display()
            );
        }
        let ledger = tempfile::Builder::new().prefix("admin-ledger-").tempdir()?;
        // Distinct per process and per validator within it, since a test
        // binary runs its tests on parallel threads.
        static STARTED: AtomicU32 = AtomicU32::new(0);
        let n = STARTED.fetch_add(1, Ordering::Relaxed);
        let base = 21_000 + ((std::process::id() * 8 + n) % 800) * 40;
        let port = |offset: u32| (base + offset).to_string();
        let child = Command::new("solana-test-validator")
            .arg("--ledger")
            .arg(ledger.path())
            .args(["--reset", "--quiet", "--bind-address", "127.0.0.1"])
            .args(["--rpc-port", &port(0)])
            .args(["--faucet-port", &port(2)])
            .args(["--gossip-port", &port(3)])
            .args(["--dynamic-port-range", &format!("{}-{}", port(4), port(39))])
            .arg("--upgradeable-program")
            .arg(DEPLOYMENT.program_id().to_string())
            .arg(program)
            .arg(authority.to_string())
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .context("spawn solana-test-validator (is it on PATH?)")?;
        let child = Reaped(child);
        let rpc_url = format!("http://127.0.0.1:{}", port(0));
        let client = dropset_admin::chain::rpc(&rpc_url);
        let deadline = Instant::now() + Duration::from_secs(90);
        while client.get_latest_blockhash().is_err() {
            if Instant::now() > deadline {
                bail!("the validator on {rpc_url} did not come up");
            }
            std::thread::sleep(Duration::from_millis(250));
        }
        Ok(Self {
            _child: child,
            _ledger: ledger,
            rpc_url,
            client,
        })
    }

    /// Airdrop `lamports` to `to` and wait for it to land.
    pub fn airdrop(&self, to: &Pubkey, lamports: u64) -> Result<()> {
        let signature = self.client.request_airdrop(to, lamports)?;
        let deadline = Instant::now() + Duration::from_secs(30);
        while !self.client.confirm_transaction(&signature)? {
            if Instant::now() > deadline {
                bail!("the airdrop to {to} did not confirm");
            }
            std::thread::sleep(Duration::from_millis(200));
        }
        Ok(())
    }

    /// Sign with `signers` (the first pays) and send, confirmed.
    pub fn send(&self, signers: &[&Keypair], ixs: &[Instruction]) -> Result<()> {
        let blockhash = self.client.get_latest_blockhash()?;
        let tx =
            Transaction::new_signed_with_payer(ixs, Some(&signers[0].pubkey()), signers, blockhash);
        self.client
            .send_and_confirm_transaction(&tx)
            .map(|_| ())
            .map_err(|e| anyhow::anyhow!("{e}"))
    }
}

/// The roles' keys, the market and the one vault the harness sets up.
pub struct World {
    pub net: Localnet,
    pub agent: TestAgent,
    pub admin: Keypair,
    pub leader: Keypair,
    pub quote: Keypair,
    pub base_mint: Pubkey,
    pub quote_mint: Pubkey,
    pub market: Pubkey,
    /// The vault's per-market number.
    pub vault: u64,
    _dir: TempDir,
    pub log: PathBuf,
}

/// The workspace's localnet program build.
pub fn program_path() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../target/deploy/dropset.so")
}

fn transfer_ix(from: &Pubkey, to: &Pubkey, lamports: u64) -> Instruction {
    let mut data = 2u32.to_le_bytes().to_vec();
    data.extend_from_slice(&lamports.to_le_bytes());
    Instruction::new_with_bytes(
        SYSTEM_PROGRAM_ID,
        &data,
        vec![AccountMeta::new(*from, true), AccountMeta::new(*to, false)],
    )
}

/// A fresh 6-decimal SPL mint with `payer` as its authority.
pub fn create_mint(net: &Localnet, payer: &Keypair) -> Result<Pubkey> {
    let mint = Keypair::new();
    let lamports = net
        .client
        .get_minimum_balance_for_rent_exemption(MINT_LEN)?;
    let mut create = 0u32.to_le_bytes().to_vec();
    create.extend_from_slice(&lamports.to_le_bytes());
    create.extend_from_slice(&(MINT_LEN as u64).to_le_bytes());
    create.extend_from_slice(&SPL_TOKEN_PROGRAM_ID.to_bytes());
    let create = Instruction::new_with_bytes(
        SYSTEM_PROGRAM_ID,
        &create,
        vec![
            AccountMeta::new(payer.pubkey(), true),
            AccountMeta::new(mint.pubkey(), true),
        ],
    );
    // InitializeMint2: decimals 6, the payer as authority, no freeze authority.
    let mut init = vec![20u8, 6];
    init.extend_from_slice(&payer.pubkey().to_bytes());
    init.push(0);
    let init = Instruction::new_with_bytes(
        SPL_TOKEN_PROGRAM_ID,
        &init,
        vec![AccountMeta::new(mint.pubkey(), false)],
    );
    net.send(&[payer, &mint], &[create, init])
        .context("create a mint")?;
    Ok(mint.pubkey())
}

impl World {
    /// Bring the whole localnet up: validator, funded keys, registry, market,
    /// one vault quoting a small ladder, and an agent holding the role keys.
    pub fn up() -> Result<Self> {
        let admin = Keypair::new();
        let leader = Keypair::new();
        let quote = Keypair::new();
        let net = Localnet::start(&program_path(), &admin.pubkey())?;
        for key in [&admin, &leader, &quote] {
            net.airdrop(&key.pubkey(), AIRDROP_LAMPORTS)?;
        }
        let program = DEPLOYMENT.program_id();
        let registry = registry_pda(&program).0;

        // The registry, its fee charged in a fresh mint (waived for admins).
        let fee_mint = create_mint(&net, &admin)?;
        let init = Init {
            payer: admin.pubkey(),
            registry,
            program_data: get_program_data_address(&program),
            fee_mint,
            fee_vault: associated_token_address(&registry, &fee_mint, &SPL_TOKEN_PROGRAM_ID),
            token_program: SPL_TOKEN_PROGRAM_ID,
            associated_token_program: ATA_PROGRAM_ID,
            system_program: SYSTEM_PROGRAM_ID,
        }
        .instruction(
            DEPLOYMENT,
            InitInstructionArgs {
                genesis_admin: admin.pubkey(),
                fee_atoms: 1_000_000,
            },
        );
        let topup = transfer_ix(&admin.pubkey(), &registry, RENT_TOPUP_LAMPORTS);
        net.send(&[&admin], &[init, topup]).context("init")?;

        // The market.
        let base_mint = create_mint(&net, &admin)?;
        let quote_mint = create_mint(&net, &admin)?;
        let market = market_pda(&program, &base_mint, &quote_mint).0;
        let fee_source = Pubkey::new_unique();
        let registry_fee_treasury =
            associated_token_address(&registry, &fee_mint, &SPL_TOKEN_PROGRAM_ID);
        let create_market = CreateMarket {
            payer: admin.pubkey(),
            registry,
            base_mint,
            quote_mint,
            base_token_program: SPL_TOKEN_PROGRAM_ID,
            quote_token_program: SPL_TOKEN_PROGRAM_ID,
            market,
            base_treasury: associated_token_address(&market, &base_mint, &SPL_TOKEN_PROGRAM_ID),
            quote_treasury: associated_token_address(&market, &quote_mint, &SPL_TOKEN_PROGRAM_ID),
            fee_mint,
            fee_token_program: SPL_TOKEN_PROGRAM_ID,
            payer_fee_source: fee_source,
            registry_fee_treasury,
            system_program: SYSTEM_PROGRAM_ID,
            associated_token_program: ATA_PROGRAM_ID,
        }
        .instruction(DEPLOYMENT);
        let topup = transfer_ix(&admin.pubkey(), &market, RENT_TOPUP_LAMPORTS);
        net.send(&[&admin], &[create_market, topup])
            .context("create_market")?;

        // One vault for the leader, quoted by the quote key.
        let create_vault = CreateVault {
            payer: admin.pubkey(),
            registry,
            market,
            fee_mint,
            fee_token_program: SPL_TOKEN_PROGRAM_ID,
            payer_fee_source: fee_source,
            registry_fee_treasury,
            system_program: SYSTEM_PROGRAM_ID,
            event_authority: event_authority(&program),
            program,
        }
        .instruction(
            DEPLOYMENT,
            CreateVaultInstructionArgs {
                perf_fee_rate: 0,
                quote_authority: quote.pubkey(),
                allow_outside_depositors: false,
                leader_override: leader.pubkey(),
                name: "TEST".to_string(),
            },
        );
        let topup = transfer_ix(&admin.pubkey(), &market, RENT_TOPUP_LAMPORTS);
        net.send(&[&admin], &[create_vault, topup])
            .context("create_vault")?;
        let vault = 1;

        let dir = tempfile::Builder::new().prefix("admin-world-").tempdir()?;
        let log = dir.path().join("admin.log");
        let agent = TestAgent::start()?;
        for key in [&admin, &leader, &quote] {
            agent.add(key)?;
        }
        let world = Self {
            net,
            agent,
            admin,
            leader,
            quote,
            base_mint,
            quote_mint,
            market,
            vault,
            _dir: dir,
            log,
        };
        world.quote_ladder()?;
        Ok(world)
    }

    /// Set a small two-sided ladder on the vault, signed by the quote key.
    pub fn quote_ladder(&self) -> Result<()> {
        let mut profile: LiquidityProfile = bytemuck::Zeroable::zeroed();
        for level in [&mut profile.bids[0], &mut profile.asks[0]] {
            level.price_offset_ppm = 1_000.into();
            level.size_bps = 500.into();
            level.expiry_offset_secs = 600.into();
            level.expiry_offset_slots = 1_000.into();
        }
        let idx = self.vault_sector()?;
        let ix = set_liquidity_profile_ix(
            DEPLOYMENT,
            self.quote.pubkey(),
            self.market,
            idx,
            profile_bytes(&profile),
        );
        self.net.send(&[&self.quote], &[ix]).context("set a ladder")
    }

    /// The market's legs, both SPL mints the harness made.
    pub fn legs(&self) -> Legs {
        Legs {
            base_mint: self.base_mint,
            base_token_program: SPL_TOKEN_PROGRAM_ID,
            base_treasury: associated_token_address(
                &self.market,
                &self.base_mint,
                &SPL_TOKEN_PROGRAM_ID,
            ),
            quote_mint: self.quote_mint,
            quote_token_program: SPL_TOKEN_PROGRAM_ID,
            quote_treasury: associated_token_address(
                &self.market,
                &self.quote_mint,
                &SPL_TOKEN_PROGRAM_ID,
            ),
        }
    }

    /// Mint `(base, quote)` atoms into `owner`'s token accounts, creating
    /// them; the admin is both mints' authority and pays.
    pub fn fund_tokens(&self, owner: &Pubkey, (base, quote): (u64, u64)) -> Result<()> {
        let legs = self.legs();
        let (base_ata, quote_ata) = legs.atas(owner);
        let admin = self.admin.pubkey();
        let ixs = [
            create_ata_idempotent_ix(&admin, owner, &self.base_mint, &SPL_TOKEN_PROGRAM_ID),
            create_ata_idempotent_ix(&admin, owner, &self.quote_mint, &SPL_TOKEN_PROGRAM_ID),
            mint_to_ix(&admin, &self.base_mint, &base_ata, base),
            mint_to_ix(&admin, &self.quote_mint, &quote_ata, quote),
        ];
        self.net.send(&[&self.admin], &ixs).context("fund tokens")
    }

    /// Seed the vault with `(base, quote)` atoms, the leader signing: the
    /// two-leg first deposit a top-up needs.
    pub fn seed(&self, (base, quote): (u64, u64)) -> Result<()> {
        self.fund_tokens(&self.leader.pubkey(), (base, quote))?;
        let ix = seed_leader_ix(
            Cluster::Localnet,
            &self.leader.pubkey(),
            &self.market,
            &self.legs(),
            self.vault_sector()?,
            (base, quote),
        );
        self.net
            .send(&[&self.leader], &[ix])
            .context("seed the vault")
    }

    /// `owner`'s `(base, quote)` token balances, zero for an absent account.
    pub fn tokens(&self, owner: &Pubkey) -> (u64, u64) {
        let (base_ata, quote_ata) = self.legs().atas(owner);
        let amount = |ata: &Pubkey| {
            self.net
                .client
                .get_token_account_balance(ata)
                .map(|b| b.amount.parse().unwrap())
                .unwrap_or(0)
        };
        (amount(&base_ata), amount(&quote_ata))
    }

    /// `key`'s balance now, in lamports.
    pub fn balance(&self, key: &Keypair) -> u64 {
        self.net.client.get_balance(&key.pubkey()).unwrap()
    }

    /// The registry's admin set as the chain holds it now.
    pub fn admins(&self) -> Vec<Pubkey> {
        let registry = registry_pda(&DEPLOYMENT.program_id()).0;
        let account = self.net.client.get_account(&registry).unwrap();
        dropset_admin::registry::decode_admins(&account.data).expect("the registry decodes")
    }

    /// Vault `#seq` on the market as the chain holds it now.
    pub fn read_vault_seq(&self, seq: u64) -> Option<dropset_sdk::layout::Vault> {
        let account = self.net.client.get_account(&self.market).ok()?;
        let view = dropset_sdk::layout::MarketView::load(&account.data).ok()?;
        view.sectors()
            .iter()
            .find(|v| !v.is_free() && v.seq.get() == seq)
            .copied()
    }

    /// The vault's sector index, from a fresh market read.
    pub fn vault_sector(&self) -> Result<u32> {
        self.read_vault().map(|(idx, _)| idx)
    }

    /// The vault as the chain holds it now.
    pub fn read_vault(&self) -> Result<(u32, dropset_sdk::layout::Vault)> {
        let account = self.net.client.get_account(&self.market)?;
        let view = dropset_sdk::layout::MarketView::load(&account.data)
            .map_err(|e| anyhow::anyhow!("{e:?}"))?;
        view.sectors()
            .iter()
            .enumerate()
            .find(|(_, v)| !v.is_free() && v.seq.get() == self.vault)
            .map(|(idx, v)| (idx as u32, *v))
            .context("the vault is not on the market")
    }

    /// The config a command runs with against this localnet.
    pub fn config(&self) -> Config {
        let text = format!(
            "cluster = \"localnet\"\nrpc_url = \"{}\"\nbase_mint = \"{}\"\n\
             quote_mint = \"{}\"\nadmin = \"{}\"\nleader = \"{}\"\nquote = \"{}\"\n\
             ssh_sock = \"{}\"\nlog = \"{}\"\n",
            self.net.rpc_url,
            self.base_mint,
            self.quote_mint,
            self.admin.pubkey(),
            self.leader.pubkey(),
            self.quote.pubkey(),
            self.agent.socket.display(),
            self.log.display(),
        );
        Config::parse(&text).expect("the harness config parses")
    }
}
