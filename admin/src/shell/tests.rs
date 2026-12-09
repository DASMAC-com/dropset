//! The shell's failure paths over a fake chain, driven by `cancel-quote`:
//! each stop the spec's failure table names for it, and the happy path.

use super::*;
use crate::cancel_quote::CancelQuote;
use crate::chain::FreshAccount;
use crate::cluster::MAINNET_GENESIS_HASH;
use dropset_sdk::layout::{MarketHeader, Vault, ACCOUNT_DISCRIMINATOR_LEN, VAULT_ALIGN};
use solana_keypair::Keypair;
use solana_message::Hash;
use solana_signer::SignerError;
use std::cell::{Cell, RefCell};
use std::collections::VecDeque;

const LOCAL_GENESIS: &str = "SomeFreshTestValidatorGenesis1111111111111";
const SEQ: u64 = 7;

/// A market slab holding one quoting vault `#SEQ` at sector 1 (sector 0 is
/// free), with `quote` as its quote authority.
fn slab(quote: &Pubkey, edit: impl FnOnce(&mut Vault)) -> Vec<u8> {
    let header_len = std::mem::size_of::<MarketHeader>();
    let len_at = ACCOUNT_DISCRIMINATOR_LEN + header_len;
    let start = (len_at + 4 + VAULT_ALIGN - 1) & !(VAULT_ALIGN - 1);
    let mut vaults = [<Vault as bytemuck::Zeroable>::zeroed(); 2];
    let v = &mut vaults[1];
    v.leader = Pubkey::new_unique().to_bytes();
    v.quote_authority = quote.to_bytes();
    v.seq = SEQ.into();
    v.profile.bids[0].size_bps = 500.into();
    v.profile.asks[0].size_bps = 500.into();
    edit(v);
    let mut data = vec![0u8; start];
    data[len_at..len_at + 4].copy_from_slice(&2u32.to_le_bytes());
    data.extend_from_slice(bytemuck::cast_slice(&vaults));
    data
}

/// A scripted chain. Each `*_fails` counts calls that fail before one
/// succeeds; `statuses` is played out in order, its last entry repeating.
struct Fake {
    genesis: RefCell<VecDeque<&'static str>>,
    genesis_fails: Cell<u32>,
    markets: RefCell<VecDeque<Vec<u8>>>,
    owner: Pubkey,
    account_fails: Cell<u32>,
    balance: u64,
    sim_err: Option<String>,
    send_fails: Cell<u32>,
    statuses: RefCell<VecDeque<Result<Status, ()>>>,
    height: Cell<u64>,
    sent: RefCell<Vec<Transaction>>,
}

impl Fake {
    fn new(config: &Config) -> Self {
        Self {
            genesis: RefCell::new([LOCAL_GENESIS].into()),
            genesis_fails: Cell::new(0),
            markets: RefCell::new([slab(&config.quote, |_| {})].into()),
            owner: config.cluster.program_id(),
            account_fails: Cell::new(0),
            balance: 1_000_000,
            sim_err: None,
            send_fails: Cell::new(0),
            statuses: RefCell::new([Ok(Status::Pending), Ok(Status::Confirmed)].into()),
            height: Cell::new(0),
            sent: RefCell::new(Vec::new()),
        }
    }

    fn fail(counter: &Cell<u32>) -> Result<()> {
        if counter.get() > 0 {
            counter.set(counter.get() - 1);
            bail!("RPC transport error (detail withheld)");
        }
        Ok(())
    }

    /// Pop the front of `queue`, keeping the last entry.
    fn next<T: Clone>(queue: &RefCell<VecDeque<T>>) -> T {
        let mut q = queue.borrow_mut();
        if q.len() > 1 {
            q.pop_front().unwrap()
        } else {
            q[0].clone()
        }
    }
}

impl Chain for Fake {
    fn genesis_hash(&self) -> Result<String> {
        Self::fail(&self.genesis_fails)?;
        Ok(Self::next(&self.genesis).to_string())
    }
    fn account(&self, _: &Pubkey) -> Result<Option<FreshAccount>> {
        Self::fail(&self.account_fails)?;
        Ok(Some(FreshAccount {
            owner: self.owner,
            data: Self::next(&self.markets),
        }))
    }
    fn balance(&self, _: &Pubkey) -> Result<u64> {
        Ok(self.balance)
    }
    fn latest_blockhash(&self) -> Result<(Hash, u64)> {
        Ok((Hash::new_from_array([9; 32]), 100))
    }
    fn block_height(&self) -> Result<u64> {
        Ok(self.height.get())
    }
    fn simulate(&self, _: &Transaction) -> Result<Simulation> {
        Ok(Simulation {
            err: self.sim_err.clone(),
            logs: vec!["Program log: refused".into()],
            units: Some(1_234),
        })
    }
    fn send(&self, tx: &Transaction) -> Result<Signature> {
        Self::fail(&self.send_fails)?;
        self.sent.borrow_mut().push(tx.clone());
        Ok(tx.signatures[0])
    }
    fn status(&self, _: &Signature) -> Result<Status> {
        Self::next(&self.statuses).map_err(|()| anyhow!("status read failed"))
    }
}

/// A signer whose SSH agent prompt was declined.
struct Declined(Pubkey);

impl Signer for Declined {
    fn try_pubkey(&self) -> Result<Pubkey, SignerError> {
        Ok(self.0)
    }
    fn try_sign_message(&self, _: &[u8]) -> Result<Signature, SignerError> {
        Err(SignerError::UserCancel("prompt declined".into()))
    }
    fn is_interactive(&self) -> bool {
        true
    }
}

struct Run {
    result: Result<Outcome>,
    out: String,
    log: String,
}

fn config(quote: &Keypair) -> Config {
    let text = format!(
        "cluster = \"localnet\"\nrpc_url = \"http://127.0.0.1:8899\"\n\
         base_mint = \"{}\"\nquote_mint = \"{}\"\nadmin = \"{}\"\nleader = \"{}\"\n\
         quote = \"{}\"\nlog = \"unused\"\n",
        Pubkey::new_unique(),
        Pubkey::new_unique(),
        Pubkey::new_unique(),
        Pubkey::new_unique(),
        quote.pubkey(),
    );
    Config::parse(&text).unwrap()
}

fn run_with(config: &Config, chain: &Fake, signer: &dyn Signer, typed: &str) -> Run {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("admin.log");
    let log = SendLog::open(&path, config.cluster).unwrap();
    let mut input = typed.as_bytes();
    let mut out = Vec::new();
    let signers = [signer];
    let mut io = Io {
        chain,
        signers: &signers,
        input: &mut input,
        out: &mut out,
        log: &log,
        pacing: Pacing {
            retry_delay: Duration::ZERO,
            poll_interval: Duration::ZERO,
            confirm_timeout: Duration::from_secs(5),
        },
    };
    let result = run(&CancelQuote { vault: SEQ }, config, &mut io);
    Run {
        result,
        out: String::from_utf8(out).unwrap(),
        log: std::fs::read_to_string(&path).unwrap_or_default(),
    }
}

fn err(run: &Run) -> String {
    format!("{:#}", run.result.as_ref().unwrap_err())
}

#[test]
fn a_confirmed_cancel_sends_one_zero_profile_signed_and_paid_by_the_quote_key() {
    let quote = Keypair::new();
    let config = config(&quote);
    let chain = Fake::new(&config);
    let run = run_with(&config, &chain, &quote, "yes\n");
    let Ok(Outcome::Confirmed(sigs)) = &run.result else {
        panic!("{:?}\n{}", run.result, run.out);
    };
    let sent = chain.sent.borrow();
    assert_eq!(sent.len(), 1);
    let tx = &sent[0];
    assert_eq!(
        tx.message.account_keys[0],
        quote.pubkey(),
        "the quote key pays"
    );
    assert_eq!(tx.message.header.num_required_signatures, 1);
    assert!(tx.signatures[0].verify(quote.pubkey().as_ref(), &tx.message_data()));
    assert_eq!(sigs, &vec![tx.signatures[0]]);
    assert!(
        run.out.contains("bids 500 bps, asks 500 bps"),
        "{}",
        run.out
    );
    assert!(run.out.contains("signs: quote"), "{}", run.out);
    assert!(
        !run.out.contains("PERMANENT"),
        "a cancel is reversible: {}",
        run.out
    );
    assert!(run.log.contains("status=sent") && run.log.contains("status=confirmed"));
    assert!(run.log.contains("vault=7") && run.log.contains("command=cancel-quote"));
}

#[test]
fn anything_but_a_typed_yes_sends_nothing() {
    let quote = Keypair::new();
    let config = config(&quote);
    for typed in ["y\n", "\n", "", "no\n", "YES please\n"] {
        let chain = Fake::new(&config);
        let run = run_with(&config, &chain, &quote, typed);
        assert!(err(&run).contains("nothing sent"), "{typed:?}");
        assert!(chain.sent.borrow().is_empty());
    }
}

#[test]
fn a_wrong_cluster_refuses_before_the_plan() {
    let quote = Keypair::new();
    let config = config(&quote);
    let chain = Fake::new(&config);
    chain.genesis.replace([MAINNET_GENESIS_HASH].into());
    let run = run_with(&config, &chain, &quote, "yes\n");
    assert!(err(&run).contains("MAINNET-BETA"), "{}", err(&run));
    assert!(
        !run.out.contains("cancel-quote on"),
        "no plan printed: {}",
        run.out
    );
    // A genesis that turns into mainnet after the `yes` refuses too.
    let chain = Fake::new(&config);
    chain
        .genesis
        .replace([LOCAL_GENESIS, MAINNET_GENESIS_HASH].into());
    let run = run_with(&config, &chain, &quote, "yes\n");
    assert!(err(&run).contains("MAINNET-BETA"));
    assert!(chain.sent.borrow().is_empty());
}

#[test]
fn a_state_change_between_plan_and_yes_refuses() {
    let quote = Keypair::new();
    let config = config(&quote);
    let chain = Fake::new(&config);
    let moved = slab(&config.quote, |v| v.profile.bids[0].size_bps = 900.into());
    chain
        .markets
        .replace([slab(&config.quote, |_| {}), moved].into());
    let run = run_with(&config, &chain, &quote, "yes\n");
    assert!(
        err(&run).contains("state changed since the plan"),
        "{}",
        err(&run)
    );
    assert!(chain.sent.borrow().is_empty());
    // A vault the work already reached in between refuses as done.
    let chain = Fake::new(&config);
    let zeroed = slab(&config.quote, |v| v.profile = bytemuck::Zeroable::zeroed());
    chain
        .markets
        .replace([slab(&config.quote, |_| {}), zeroed].into());
    let run = run_with(&config, &chain, &quote, "yes\n");
    assert!(err(&run).contains("already zero"), "{}", err(&run));
}

#[test]
fn a_lost_confirmation_reports_unknown_with_the_signature() {
    let quote = Keypair::new();
    let config = config(&quote);
    // The blockhash expires with the signature never seen.
    let chain = Fake::new(&config);
    chain.statuses.replace([Ok(Status::Pending)].into());
    chain.height.set(101);
    let run = run_with(&config, &chain, &quote, "yes\n");
    let Ok(Outcome::Unknown {
        signature,
        confirmed,
    }) = &run.result
    else {
        panic!("{:?}", run.result);
    };
    assert!(confirmed.is_empty());
    assert!(run.out.contains(&signature.to_string()), "{}", run.out);
    assert!(run.out.contains("blockhash has expired"), "{}", run.out);
    assert!(run.out.contains("Run the command again"), "{}", run.out);
    assert!(run.log.contains("status=unknown"), "{}", run.log);
    // Two status reads failing in a row is lost too — and with the blockhash
    // still live, a re-run is not yet advised: the first could still land.
    let chain = Fake::new(&config);
    chain.statuses.replace([Err(())].into());
    let run = run_with(&config, &chain, &quote, "yes\n");
    assert!(
        matches!(run.result, Ok(Outcome::Unknown { .. })),
        "{:?}",
        run.result
    );
    assert!(
        run.out.contains("still land until block height 100"),
        "{}",
        run.out
    );
    assert!(!run.out.contains("blockhash has expired"), "{}", run.out);
}

#[test]
fn a_rerun_after_a_lost_confirmation_refuses_when_the_work_is_done() {
    let quote = Keypair::new();
    let config = config(&quote);
    // The first run sends, then loses the confirmation.
    let chain = Fake::new(&config);
    chain.statuses.replace([Ok(Status::Pending)].into());
    chain.height.set(101);
    let first = run_with(&config, &chain, &quote, "yes\n");
    assert!(
        matches!(first.result, Ok(Outcome::Unknown { .. })),
        "{:?}",
        first.result
    );
    assert_eq!(chain.sent.borrow().len(), 1);
    // It had landed: the re-run reads the zeroed profile and sends nothing.
    let landed = slab(&config.quote, |v| v.profile = bytemuck::Zeroable::zeroed());
    chain.markets.replace([landed].into());
    let again = run_with(&config, &chain, &quote, "yes\n");
    assert!(
        err(&again).contains("already zero — nothing to send"),
        "{}",
        err(&again)
    );
    assert_eq!(chain.sent.borrow().len(), 1, "the re-run sent nothing");
}

#[test]
fn a_send_that_fails_twice_is_unknown_not_nothing_sent() {
    let quote = Keypair::new();
    let config = config(&quote);
    let chain = Fake::new(&config);
    chain.send_fails.set(2);
    chain.statuses.replace([Ok(Status::Pending)].into());
    chain.height.set(101);
    let run = run_with(&config, &chain, &quote, "yes\n");
    let Ok(Outcome::Unknown { signature, .. }) = &run.result else {
        panic!("{:?}\n{}", run.result, run.out);
    };
    assert!(
        run.out.contains("may still have reached the node"),
        "{}",
        run.out
    );
    assert!(run.out.contains(&signature.to_string()), "{}", run.out);
    assert!(run.log.contains("status=attempted"), "{}", run.log);
    assert!(!run.out.contains("nothing sent"), "{}", run.out);
}

#[test]
fn a_transaction_that_lands_and_fails_is_an_error_naming_it() {
    let quote = Keypair::new();
    let config = config(&quote);
    let chain = Fake::new(&config);
    chain
        .statuses
        .replace([Ok(Status::Failed("custom program error: 0x1".into()))].into());
    let run = run_with(&config, &chain, &quote, "yes\n");
    let e = err(&run);
    assert!(e.contains("landed and failed on chain"), "{e}");
    assert!(
        e.contains(&chain.sent.borrow()[0].signatures[0].to_string()),
        "{e}"
    );
    assert!(run.log.contains("status=failed"), "{}", run.log);
}

#[test]
fn an_rpc_failure_gets_one_retry_then_stops() {
    let quote = Keypair::new();
    let config = config(&quote);
    // One failure on each call is absorbed by its retry.
    let chain = Fake::new(&config);
    chain.genesis_fails.set(1);
    chain.account_fails.set(1);
    chain.send_fails.set(1);
    let run = run_with(&config, &chain, &quote, "yes\n");
    assert!(
        matches!(run.result, Ok(Outcome::Confirmed(_))),
        "{:?}",
        run.result
    );
    assert!(run.out.contains("retrying once"), "{}", run.out);
    // Two in a row before the send stop the command, nothing sent. (A send
    // failing twice is its own test: the transaction may have gone out.)
    for which in ["genesis", "account"] {
        let chain = Fake::new(&config);
        match which {
            "genesis" => chain.genesis_fails.set(2),
            _ => chain.account_fails.set(2),
        }
        let run = run_with(&config, &chain, &quote, "yes\n");
        assert!(run.result.is_err(), "{which}");
        assert!(chain.sent.borrow().is_empty(), "{which}");
        assert!(err(&run).contains("failed twice"), "{which}: {}", err(&run));
    }
}

#[test]
fn a_short_fee_balance_refuses_naming_the_amount() {
    let quote = Keypair::new();
    let config = config(&quote);
    let mut chain = Fake::new(&config);
    chain.balance = 1_000;
    let run = run_with(&config, &chain, &quote, "yes\n");
    let e = err(&run);
    assert!(
        e.contains("holds 1000 lamports") && e.contains("fee of 5000 lamports"),
        "{e}"
    );
    assert!(e.contains("at least 4000"), "{e}");
    assert!(chain.sent.borrow().is_empty());
}

#[test]
fn a_declined_or_locked_agent_stops_naming_the_key_and_the_count() {
    let quote = Keypair::new();
    let config = config(&quote);
    let chain = Fake::new(&config);
    let run = run_with(&config, &chain, &Declined(quote.pubkey()), "yes\n");
    let e = err(&run);
    assert!(e.contains(&format!("quote key {}", quote.pubkey())), "{e}");
    assert!(
        e.contains("0 of 1 signatures made") && e.contains("nothing sent"),
        "{e}"
    );
    assert!(chain.sent.borrow().is_empty());
}

#[test]
fn a_signature_that_does_not_verify_is_refused() {
    let quote = Keypair::new();
    let config = config(&quote);
    let chain = Fake::new(&config);
    // A key that answers for the quote address but signs with another seed.
    struct Liar(Pubkey, Keypair);
    impl Signer for Liar {
        fn try_pubkey(&self) -> Result<Pubkey, SignerError> {
            Ok(self.0)
        }
        fn try_sign_message(&self, m: &[u8]) -> Result<Signature, SignerError> {
            self.1.try_sign_message(m)
        }
        fn is_interactive(&self) -> bool {
            false
        }
    }
    let run = run_with(
        &config,
        &chain,
        &Liar(quote.pubkey(), Keypair::new()),
        "yes\n",
    );
    assert!(err(&run).contains("does not verify"), "{}", err(&run));
    assert!(chain.sent.borrow().is_empty());
}

#[test]
fn a_program_rejection_in_simulation_sends_nothing() {
    let quote = Keypair::new();
    let config = config(&quote);
    let mut chain = Fake::new(&config);
    chain.sim_err = Some("InstructionError(0, Custom(6000))".into());
    let run = run_with(&config, &chain, &quote, "yes\n");
    let e = err(&run);
    assert!(
        e.contains("would reject") && e.contains("Program log"),
        "{e}"
    );
    assert!(chain.sent.borrow().is_empty());
}

#[test]
fn a_vault_this_quote_key_cannot_sign_for_or_a_closed_one_is_refused() {
    let quote = Keypair::new();
    let config = config(&quote);
    let chain = Fake::new(&config);
    let other = Pubkey::new_unique();
    chain.markets.replace([slab(&other, |_| {})].into());
    let run = run_with(&config, &chain, &quote, "yes\n");
    assert!(err(&run).contains("freeze-vault"), "{}", err(&run));
    let chain = Fake::new(&config);
    chain
        .markets
        .replace([slab(&config.quote, |v| v.tombstoned = 1)].into());
    let run = run_with(&config, &chain, &quote, "yes\n");
    assert!(err(&run).contains("closed"), "{}", err(&run));
    let chain = Fake::new(&config);
    chain
        .markets
        .replace([slab(&config.quote, |v| v.seq = 8.into())].into());
    let run = run_with(&config, &chain, &quote, "yes\n");
    assert!(err(&run).contains("no vault #7"), "{}", err(&run));
}
