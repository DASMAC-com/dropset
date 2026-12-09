//! The shape every command shares, with no terminal in it: check the
//! genesis, read once and print the plan, take a typed `yes`, re-read and
//! re-check, then sign, verify, send, confirm and log each transaction.
//!
//! A command is an [`Operation`]: a plan function over [`Chain`] reads that
//! refuses when the work is already done or the program would reject it, and
//! a state fingerprint the shell compares after the `yes`. The shell owns
//! everything else, so no command can skip a step:
//!
//! - The signer pays, in every case: a transaction's payer is always one of
//!   its required signers. The plan reads each payer's balance and refuses,
//!   naming the amount, when it will not cover the fee.
//! - `PERMANENT` marks a plan that cannot be undone.
//! - No flag skips the `yes`.
//! - Each RPC call gets one bounded retry, then the command stops.
//! - A send whose confirmation is lost reports [`Outcome::Unknown`] with the
//!   signature; a re-run re-reads and refuses if the work is done.
//! - Every line printed passes through [`crate::cluster::redact`].

use crate::chain::{Chain, Simulation, Status};
use crate::cluster::{redact, Cluster};
use crate::config::Config;
use crate::log::SendLog;
use anyhow::{anyhow, bail, Context, Result};
use solana_instruction::Instruction;
use solana_message::Message;
use solana_pubkey::Pubkey;
use solana_signature::Signature;
use solana_signer::Signer;
use solana_transaction::Transaction;
use std::io::{BufRead, Write};
use std::time::{Duration, Instant};

#[cfg(test)]
mod tests;

/// The base fee per signature, in lamports. The tool sets no priority fee.
pub const LAMPORTS_PER_SIGNATURE: u64 = 5_000;

/// One transaction of a plan.
#[derive(Clone, Debug)]
pub struct PlannedTx {
    pub label: String,
    /// Every required signer, by role; the first is the payer.
    pub signers: Vec<(&'static str, Pubkey)>,
    pub instructions: Vec<Instruction>,
}

impl PlannedTx {
    /// The payer: the first signer, so it is always a required signer.
    pub fn payer(&self) -> Pubkey {
        self.signers[0].1
    }

    /// The fee, in lamports.
    pub fn fee(&self) -> u64 {
        LAMPORTS_PER_SIGNATURE * self.signers.len() as u64
    }
}

/// What a command will do, as one read found the chain.
#[derive(Clone, Debug)]
pub struct Plan {
    /// The state read and what changes, one line each.
    pub lines: Vec<String>,
    /// Whether the command cannot be undone.
    pub permanent: bool,
    pub txs: Vec<PlannedTx>,
    /// The state the plan rests on; the re-read after the `yes` must match.
    pub state: Vec<u8>,
    /// Fields every log line for this run carries (the vault, say).
    pub log_fields: Vec<(&'static str, String)>,
}

/// Why a plan was not made: a read that failed, which the shell retries
/// once, or a refusal, which it does not.
#[derive(Debug)]
pub enum PlanError {
    Read(anyhow::Error),
    Refused(anyhow::Error),
}

impl PlanError {
    fn into_inner(self) -> anyhow::Error {
        match self {
            Self::Read(e) | Self::Refused(e) => e,
        }
    }
}

/// A command: its name and its plan.
pub trait Operation {
    fn name(&self) -> &'static str;
    /// The roles whose keys sign, each resolved to an SSH agent key before
    /// any plan is shown.
    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)>;
    /// Read what the command needs and build its plan, refusing when the
    /// work is already done or the program would reject it.
    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError>;
}

/// How a run ended.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Outcome {
    /// Every transaction confirmed, in order.
    Confirmed(Vec<Signature>),
    /// The last transaction was sent but its confirmation was lost: it may or
    /// may not have landed. `confirmed` are the ones before it.
    Unknown {
        signature: Signature,
        confirmed: Vec<Signature>,
    },
}

/// The pacing of retries and the confirmation wait; shortened by tests.
#[derive(Clone, Copy, Debug)]
pub struct Pacing {
    /// The pause before an RPC call's one retry.
    pub retry_delay: Duration,
    /// The pause between signature-status polls.
    pub poll_interval: Duration,
    /// The longest the confirmation wait runs, whatever the block height.
    pub confirm_timeout: Duration,
}

impl Default for Pacing {
    fn default() -> Self {
        Self {
            retry_delay: Duration::from_secs(2),
            poll_interval: Duration::from_millis(500),
            confirm_timeout: Duration::from_secs(90),
        }
    }
}

/// Everything a run talks to.
pub struct Io<'a> {
    pub chain: &'a dyn Chain,
    /// The role keys, served by the SSH agent.
    pub signers: &'a [&'a dyn Signer],
    pub input: &'a mut dyn BufRead,
    pub out: &'a mut dyn Write,
    pub log: &'a SendLog,
    pub pacing: Pacing,
}

impl Io<'_> {
    fn say(&mut self, line: &str) {
        // A failed write to the terminal is not worth stopping a send for.
        let _ = writeln!(self.out, "{}", redact(line));
    }

    /// Run `call` once, and once more after a pause when it fails.
    fn retry<T>(&mut self, what: &str, mut call: impl FnMut() -> Result<T>) -> Result<T> {
        match call() {
            Ok(v) => Ok(v),
            Err(first) => {
                self.say(&format!("{what} failed ({first:#}); retrying once"));
                std::thread::sleep(self.pacing.retry_delay);
                call().map_err(|e| anyhow!("{what} failed twice ({e:#})"))
            }
        }
    }

    fn signer(&self, address: &Pubkey) -> Option<&dyn Signer> {
        self.signers
            .iter()
            .copied()
            .find(|s| s.pubkey() == *address)
    }

    /// `op`'s plan, with one retry when its read fails.
    fn plan(&mut self, what: &str, op: &dyn Operation, config: &Config) -> Result<Plan> {
        match op.plan(config, self.chain) {
            Ok(plan) => Ok(plan),
            Err(PlanError::Refused(e)) => Err(e),
            Err(PlanError::Read(first)) => {
                self.say(&format!("{what} failed ({first:#}); retrying once"));
                std::thread::sleep(self.pacing.retry_delay);
                op.plan(config, self.chain).map_err(|e| match e {
                    PlanError::Read(e) => {
                        anyhow!("{what} failed twice — stopping, nothing sent ({e:#})")
                    }
                    refused => refused.into_inner(),
                })
            }
        }
    }
}

/// Check the endpoint is the config's cluster, with one retry.
fn check_genesis(io: &mut Io, cluster: Cluster) -> Result<()> {
    let chain = io.chain;
    let genesis = io.retry("the genesis read", || chain.genesis_hash());
    cluster.check_genesis(|| genesis)
}

/// Run `op` from the genesis check to the log. Errors before the `yes` mean
/// nothing was sent; the error says when something was.
pub fn run(op: &dyn Operation, config: &Config, io: &mut Io) -> Result<Outcome> {
    let name = op.name();
    check_genesis(io, config.cluster)?;
    let plan = io.plan("the plan's read", op, config)?;
    check_fees(io, &plan)?;
    print_plan(io, name, config, &plan);
    confirm(io)?;

    check_genesis(io, config.cluster)?;
    let again = io
        .plan("the re-read", op, config)
        .context("the re-read after `yes` refused — nothing sent")?;
    if again.state != plan.state {
        bail!("the state changed since the plan — nothing sent; run the command again");
    }

    let mut fields: Vec<(&str, String)> = vec![("command", name.to_string())];
    fields.extend(plan.log_fields.iter().map(|(k, v)| (*k, v.clone())));
    let mut confirmed = Vec::new();
    for tx in &again.txs {
        match send_one(io, tx, &fields, confirmed.len(), again.txs.len())? {
            Sent::Confirmed(signature) => confirmed.push(signature),
            Sent::Unknown(signature) => {
                return Ok(Outcome::Unknown {
                    signature,
                    confirmed,
                })
            }
        }
    }
    Ok(Outcome::Confirmed(confirmed))
}

/// Refuse when any payer's balance will not cover its transactions' fees.
fn check_fees(io: &mut Io, plan: &Plan) -> Result<()> {
    let mut payers: Vec<(&str, Pubkey, u64)> = Vec::new();
    for tx in &plan.txs {
        let (role, payer) = tx.signers[0];
        match payers.iter_mut().find(|(_, p, _)| *p == payer) {
            Some(entry) => entry.2 += tx.fee(),
            None => payers.push((role, payer, tx.fee())),
        }
    }
    let chain = io.chain;
    for (role, payer, fee) in payers {
        let balance = io.retry("the payer's balance", || chain.balance(&payer))?;
        if balance < fee {
            bail!(
                "the {role} key {payer} holds {balance} lamports, short of the fee of {fee} \
                 lamports — fund it with at least {} lamports; nothing sent",
                fee - balance
            );
        }
    }
    Ok(())
}

fn print_plan(io: &mut Io, name: &str, config: &Config, plan: &Plan) {
    io.say(&format!("{name} on {}", config.cluster.label()));
    for line in &plan.lines {
        io.say(&format!("  {line}"));
    }
    for (i, tx) in plan.txs.iter().enumerate() {
        io.say(&format!(
            "  transaction {} of {}: {} — fee {} lamports",
            i + 1,
            plan.txs.len(),
            tx.label,
            tx.fee()
        ));
        for (n, (role, key)) in tx.signers.iter().enumerate() {
            let pays = if n == 0 { ", pays" } else { "" };
            io.say(&format!("    signs: {role} {key}{pays}"));
        }
    }
    if plan.permanent {
        io.say("  PERMANENT: this cannot be undone");
    }
}

/// Take a typed `yes`. The whole word, so a reflexive `y` does not pass.
fn confirm(io: &mut Io) -> Result<()> {
    let _ = write!(io.out, "Type 'yes' to send: ");
    let _ = io.out.flush();
    let mut line = String::new();
    io.input
        .read_line(&mut line)
        .context("read the confirmation")?;
    if line.trim() != "yes" {
        bail!("not confirmed — nothing sent");
    }
    Ok(())
}

enum Sent {
    Confirmed(Signature),
    Unknown(Signature),
}

/// Simulate, sign, verify, send and confirm one transaction, logging it.
fn send_one(
    io: &mut Io,
    tx: &PlannedTx,
    fields: &[(&str, String)],
    done: usize,
    total: usize,
) -> Result<Sent> {
    let chain = io.chain;
    let nothing = |what: String| -> anyhow::Error {
        if done == 0 {
            anyhow!("{what}; nothing sent")
        } else {
            anyhow!(
                "{what}; transaction {} of {total} not sent, {done} before it confirmed",
                done + 1
            )
        }
    };
    let (blockhash, last_valid) = io
        .retry("the blockhash read", || chain.latest_blockhash())
        .map_err(|e| nothing(format!("{e:#}")))?;
    let message = Message::new_with_blockhash(&tx.instructions, Some(&tx.payer()), &blockhash);
    let mut transaction = Transaction::new_unsigned(message);
    let sim: Simulation = io
        .retry("the simulation", || chain.simulate(&transaction))
        .map_err(|e| nothing(format!("{e:#}")))?;
    if let Some(err) = sim.err {
        let logs = sim.logs.join("\n");
        return Err(nothing(format!(
            "the program would reject {}: {err}\n{logs}",
            tx.label
        )));
    }
    if let Some(units) = sim.units {
        io.say(&format!("{}: simulated at {units} compute units", tx.label));
    }

    sign(io, &mut transaction, tx).map_err(|e| nothing(format!("{e:#}")))?;
    let signature = transaction.signatures[0];
    // A log line that cannot be written never hides what happened on chain:
    // the signature is printed first, and the failure is a warning.
    let record = |io: &mut Io, status: &str| {
        let mut line: Vec<(&str, &str)> = fields.iter().map(|(k, v)| (*k, v.as_str())).collect();
        line.extend([("tx", tx.label.as_str()), ("status", status)]);
        let sig = signature.to_string();
        line.push(("signature", &sig));
        if let Err(e) = io.log.append("send", &line) {
            io.say(&format!(
                "warning: {signature} is {status}, but the log line was not written ({e:#})"
            ));
        }
    };
    // From the first attempt on, the signed transaction may have reached the
    // node, so a failed send is never "nothing sent": the wait decides.
    match io.retry("the send", || chain.send(&transaction)) {
        Ok(_) => {
            io.say(&format!("{}: sent {signature}", tx.label));
            record(io, "sent");
        }
        Err(e) => {
            io.say(&format!(
                "{}: {e:#} — it may still have reached the node; waiting on {signature}",
                tx.label
            ));
            record(io, "attempted");
        }
    }

    match wait(io, &signature, last_valid) {
        Ok(Status::Confirmed) => {
            io.say(&format!("{}: confirmed {signature}", tx.label));
            record(io, "confirmed");
            Ok(Sent::Confirmed(signature))
        }
        Ok(Status::Failed(err)) => {
            record(io, "failed");
            bail!(
                "{} landed and failed on chain ({err}): {signature}",
                tx.label
            )
        }
        Ok(Status::Pending) | Err(_) => {
            record(io, "unknown");
            // A re-run is safe only once the blockhash has expired: before
            // that the first transaction can still land after a second one.
            let expired = matches!(chain.block_height(), Ok(h) if h > last_valid);
            let next = if expired {
                "Its blockhash has expired, so it can no longer land. Run the command again: \
                 it re-reads and refuses if the work is done."
                    .to_string()
            } else {
                format!(
                    "It can still land until block height {last_valid}: wait until that has \
                     passed, then run the command again (it re-reads and refuses if the work \
                     is done)."
                )
            };
            io.say(&format!(
                "{}: its confirmation was lost — it may or may not have landed: {signature}. \
                 {next}",
                tx.label
            ));
            Ok(Sent::Unknown(signature))
        }
    }
}

/// Sign `transaction` with every role `tx` names, verifying each signature
/// against its address. Stops at the first key that does not sign, saying
/// which and how many did.
fn sign(io: &Io, transaction: &mut Transaction, tx: &PlannedTx) -> Result<()> {
    let data = transaction.message_data();
    let total = tx.signers.len();
    for (n, (role, address)) in tx.signers.iter().enumerate() {
        let signer = io
            .signer(address)
            .with_context(|| format!("no SSH agent key for the {role} {address}"))?;
        let signature = signer.try_sign_message(&data).map_err(|e| {
            anyhow!("the {role} key {address} did not sign ({e}): {n} of {total} signatures made")
        })?;
        if !signature.verify(address.as_ref(), &data) {
            bail!(
                "the {role} key {address} returned a signature that does not verify: {n} of \
                 {total} signatures made"
            );
        }
        let position = transaction
            .message
            .account_keys
            .iter()
            .take(transaction.message.header.num_required_signatures as usize)
            .position(|k| k == address)
            .with_context(|| format!("the {role} {address} is not a required signer"))?;
        transaction.signatures[position] = signature;
    }
    if transaction.signatures.contains(&Signature::default()) {
        bail!("a required signature is missing — every signer must be a planned role");
    }
    Ok(())
}

/// Poll `signature` until it lands, its blockhash expires, or the wait runs
/// out. Two failed polls in a row end the wait as unknown.
fn wait(io: &mut Io, signature: &Signature, last_valid: u64) -> Result<Status> {
    let chain = io.chain;
    let deadline = Instant::now() + io.pacing.confirm_timeout;
    let mut failures = 0;
    loop {
        match chain.status(signature) {
            Ok(Status::Pending) => failures = 0,
            Ok(done) => return Ok(done),
            Err(e) => {
                failures += 1;
                if failures >= 2 {
                    return Err(e);
                }
            }
        }
        let expired = matches!(chain.block_height(), Ok(h) if h > last_valid);
        if expired || Instant::now() >= deadline {
            // One last look: it may have landed in the final block.
            return Ok(chain.status(signature).unwrap_or(Status::Pending));
        }
        std::thread::sleep(io.pacing.poll_interval);
    }
}
