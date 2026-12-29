//! `dropset-node capture-fixture`: one Orca pool's accounts at one slot,
//! and what the chain's own program answers for a set of simulated swaps
//! on them, written as a fixture the quote is tested against
//! (`docs/node/solana.md`, "The fixture capture"). Run by hand, never in
//! CI, and it signs nothing.

mod sizes;
mod transaction;

use std::path::{Path, PathBuf};
use std::process::ExitCode;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use orca_whirlpools_client::{SwapV2, Whirlpool};
use orca_whirlpools_core::{TickArrayFacade, TickFacade, TICK_ARRAY_SIZE};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use solana_pubkey::Pubkey;

use crate::exit::Exit;
use crate::manifest::Address;
use crate::orca::accounts::{
    has_adaptive_fee, oracle, oracle_address, pool, tick_array, tick_array_address,
};
use crate::orca::arrays::{program_starts, HeldSet};
use crate::orca::chain::{clock, mint, ChainClock, MintAccount};
use crate::orca::OUT_OF_ARRAYS;
use crate::solana::{Account, RpcError, Simulated, SolanaRpc, TokenBalance, MAX_ACCOUNTS};
use sizes::Depth;
use transaction::{swap, unsigned, SWAP_PLACE};

const NAME: &str = "dropset-node capture-fixture";

const USAGE: &str = "usage: dropset-node capture-fixture <pool> <directory> \
     [--holder <token account>]...";

const CLOCK: Pubkey = Pubkey::from_str_const("SysvarC1ock11111111111111111111111111111111");
const MEMO: Pubkey = Pubkey::from_str_const("MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr");
const SYSTEM: Pubkey = Pubkey::new_from_array([0; 32]);

/// How many of the pool's recent transactions are searched for holders.
const HISTORY: usize = 40;

/// The least a fee payer must hold, in lamports; a simulation takes the fee.
const PAYER_LAMPORTS: u64 = 10_000_000;

/// The fewest filled swaps of each mode a direction must have.
const EXACT_IN: usize = 12;
const EXACT_OUT: usize = 4;

/// The command line after its first word: the pool, the directory to make,
/// and the token accounts to swap from, for a mint whose holders in the
/// pool's recent history hold too little.
#[derive(Debug, PartialEq, Eq)]
struct Args {
    pool: Address,
    directory: PathBuf,
    holders: Vec<Address>,
}

fn args(words: &[String]) -> Option<Args> {
    let [pool, directory, rest @ ..] = words else {
        return None;
    };
    let holders = rest
        .chunks(2)
        .map(|pair| match pair {
            [flag, account] if flag == "--holder" => Address::parse_solana(account),
            _ => None,
        })
        .collect::<Option<_>>()?;
    Some(Args {
        pool: Address::parse_solana(pool)?,
        directory: directory.into(),
        holders,
    })
}

/// Captures and writes one fixture, or prints why not.
pub fn run(
    words: &[String],
    solana: impl FnOnce(&str, crate::SolanaBody<'_>) -> ExitCode,
) -> ExitCode {
    let Some(args) = args(words) else {
        eprintln!("{NAME}: {USAGE}");
        return Exit::Usage.into();
    };
    if args.directory.exists() {
        eprintln!("{NAME}: {} already exists", args.directory.display());
        return Exit::Usage.into();
    }
    solana(
        NAME,
        &|rpc, runtime| match runtime.block_on(capture(rpc, &args)) {
            Ok(fixture) => match fixture.write(&args.directory) {
                Ok(()) => {
                    println!("{NAME}: wrote {}", args.directory.display());
                    Exit::Done.into()
                }
                Err(error) => {
                    eprintln!("{NAME}: cannot write the fixture: {error}");
                    Exit::Failed.into()
                }
            },
            Err(error) => {
                eprintln!("{NAME}: {error}");
                Exit::Failed.into()
            }
        },
    )
}

/// A finished capture: each account's file and bytes, and `capture.json`.
struct Fixture {
    files: Vec<(String, Vec<u8>)>,
    capture: Value,
}

impl Fixture {
    fn write(&self, directory: &Path) -> std::io::Result<()> {
        std::fs::create_dir_all(directory)?;
        for (name, bytes) in &self.files {
            std::fs::write(directory.join(name), bytes)?;
        }
        let capture = format!("{:#}\n", self.capture);
        std::fs::write(directory.join("capture.json"), capture)
    }
}

fn address(key: &Pubkey) -> Address {
    Address::Solana(key.to_bytes())
}

fn key(address: &Address) -> Result<Pubkey, String> {
    match address {
        Address::Solana(bytes) => Ok(Pubkey::new_from_array(*bytes)),
        _ => Err(format!("{address} is not a Solana address")),
    }
}

/// A read that failed, as a line.
fn failed(error: RpcError) -> String {
    error.to_string()
}

/// The token account a direction swaps from, and the other swaps into.
struct Holder {
    account: Pubkey,
    owner: Pubkey,
    amount: u64,
}

/// A token account's mint, owner and amount, which open its layout.
fn token_account(account: &Account) -> Option<(Pubkey, Pubkey, u64)> {
    let (mint, rest) = account.data.split_first_chunk::<32>()?;
    let (owner, rest) = rest.split_first_chunk::<32>()?;
    let (amount, _) = rest.split_first_chunk::<8>()?;
    Some((
        Pubkey::new_from_array(*mint),
        Pubkey::new_from_array(*owner),
        u64::from_le_bytes(*amount),
    ))
}

/// Everything about the pool that stays put across the capture.
struct Setup {
    pool: Pubkey,
    program: Pubkey,
    /// The held arrays' starts and addresses, ascending.
    arrays: Vec<(i32, Pubkey)>,
    oracle: Pubkey,
    mints: [Pubkey; 2],
    token_programs: [Pubkey; 2],
    holders: [Holder; 2],
    payer: Pubkey,
}

/// One read of the tracked accounts, decoded.
struct Frame {
    slot: u64,
    /// Every account's file name, address and bytes, `None` when absent.
    raw: Vec<(String, Pubkey, Option<Vec<u8>>)>,
    pool: Whirlpool,
    arrays: Vec<(i32, Option<TickArrayFacade>)>,
    mints: [MintAccount; 2],
    clock: ChainClock,
}

impl Setup {
    /// The tracked accounts' file names and addresses: the pool, the held
    /// arrays, the oracle when the pool has an adaptive fee, the two mints
    /// and the clock.
    fn tracked(&self, adaptive: bool) -> Vec<(String, Pubkey)> {
        let mut tracked = vec![("pool.bin".to_owned(), self.pool)];
        for (start, at) in &self.arrays {
            tracked.push((format!("array_{start}.bin"), *at));
        }
        if adaptive {
            tracked.push(("oracle.bin".to_owned(), self.oracle));
        }
        tracked.push(("mint_a.bin".to_owned(), self.mints[0]));
        tracked.push(("mint_b.bin".to_owned(), self.mints[1]));
        tracked.push(("clock.bin".to_owned(), CLOCK));
        tracked
    }

    /// The tracked accounts at one slot no older than `since`.
    async fn frame(
        &self,
        rpc: &SolanaRpc<'_>,
        adaptive: bool,
        since: u64,
    ) -> Result<Frame, String> {
        let tracked = self.tracked(adaptive);
        let keys: Vec<Address> = tracked.iter().map(|(_, key)| address(key)).collect();
        let read = rpc.read_since(&keys, since).await.map_err(failed)?;
        let found = |at: &Pubkey| {
            let held = read.accounts.iter().find(|(key, _)| *key == address(at));
            held.and_then(|(_, account)| account.as_ref())
        };
        let needed = |at: &Pubkey| found(at).ok_or_else(|| format!("no account at {at}"));

        let mut arrays = Vec::new();
        for (start, at) in &self.arrays {
            let array = found(at).map(|account| tick_array(&account.data));
            let array = array.transpose().map_err(|error| error.to_string())?;
            arrays.push((*start, array.map(|account| account.array)));
        }
        if adaptive {
            oracle(&needed(&self.oracle)?.data).map_err(|error| error.to_string())?;
        }
        let decode_mint = |at: &Pubkey| {
            let account = needed(at)?;
            mint(&key(&account.owner)?, &account.data).map_err(|error| error.to_string())
        };
        Ok(Frame {
            slot: read.slot,
            pool: pool(&needed(&self.pool)?.data).map_err(|error| error.to_string())?,
            arrays,
            mints: [decode_mint(&self.mints[0])?, decode_mint(&self.mints[1])?],
            clock: clock(&needed(&CLOCK)?.data).map_err(|error| error.to_string())?,
            raw: tracked
                .into_iter()
                .map(|(name, at)| {
                    let bytes = found(&at).map(|account| account.data.clone());
                    (name, at, bytes)
                })
                .collect(),
        })
    }

    /// The swap's accounts for a direction from `current`: the program's
    /// three tick arrays, the last repeated where the tick bounds leave
    /// fewer, and each token's holder, paying on one side and paid on the
    /// other.
    fn accounts(&self, pool: &Whirlpool, a_to_b: bool) -> Option<(SwapV2, Vec<i32>)> {
        let starts = program_starts(pool.tick_current_index, pool.tick_spacing, a_to_b)?;
        let array = |place: usize| {
            let start = starts.get(place).or(starts.last())?;
            tick_array_address(&self.program, &self.pool, *start)
        };
        let [from_a, from_b] = &self.holders;
        let accounts = SwapV2 {
            token_program_a: self.token_programs[0],
            token_program_b: self.token_programs[1],
            memo_program: MEMO,
            token_authority: if a_to_b { from_a.owner } else { from_b.owner },
            whirlpool: self.pool,
            token_mint_a: self.mints[0],
            token_mint_b: self.mints[1],
            token_owner_account_a: from_a.account,
            token_vault_a: pool.token_vault_a,
            token_owner_account_b: from_b.account,
            token_vault_b: pool.token_vault_b,
            tick_array0: array(0)?,
            tick_array1: array(1)?,
            tick_array2: array(2)?,
            oracle: self.oracle,
        };
        Some((accounts, starts))
    }
}

/// Reads the pool once and finds everything the capture needs beside it.
async fn setup(rpc: &SolanaRpc<'_>, args: &Args) -> Result<(Setup, Whirlpool), String> {
    let read = rpc.read_since(&[args.pool], 0).await.map_err(failed)?;
    let [(_, Some(account))] = &read.accounts[..] else {
        return Err(format!("no account at {}", args.pool));
    };
    let decoded = pool(&account.data).map_err(|error| error.to_string())?;
    let (address_of, program) = (key(&args.pool)?, key(&account.owner)?);
    let held = HeldSet::new(decoded.tick_current_index, decoded.tick_spacing)
        .ok_or("the pool's tick is out of range")?;
    let arrays = held
        .arrays()
        .iter()
        .map(|array| {
            let at = tick_array_address(&program, &address_of, array.start)?;
            Some((array.start, at))
        })
        .collect::<Option<_>>()
        .ok_or("no tick array address")?;

    let mints = [decoded.token_mint_a, decoded.token_mint_b];
    let read = rpc
        .read_since(&mints.map(|mint| address(&mint)), 0)
        .await
        .map_err(failed)?;
    let owner = |place: usize| match read.accounts.get(place) {
        Some((_, Some(account))) => key(&account.owner),
        _ => Err(format!("no mint at {}", mints[place])),
    };
    let token_programs = [owner(0)?, owner(1)?];
    let (holders, payer) = parties(rpc, args, &decoded).await?;
    let setup = Setup {
        pool: address_of,
        program,
        arrays,
        oracle: oracle_address(&program, &address_of).ok_or("no oracle address")?,
        mints,
        token_programs,
        holders,
        payer,
    };
    Ok((setup, decoded))
}

/// A holder of each token and a wallet to pay the simulated fee, from the
/// pool's recent transactions: of the token accounts in them, the one that
/// holds most of a mint now, the pool's own vaults aside, unless `--holder`
/// names one. A holder need not be a wallet, since no signature is checked.
async fn parties(
    rpc: &SolanaRpc<'_>,
    args: &Args,
    pool: &Whirlpool,
) -> Result<([Holder; 2], Pubkey), String> {
    let page = rpc
        .signatures(args.pool, None, HISTORY)
        .await
        .map_err(failed)?;
    let mut candidates = args.holders.clone();
    let mut payers = Vec::new();
    for listed in page.listed.iter().filter(|listed| !listed.failed) {
        // A transaction in a version the client does not read is passed over.
        let Ok(tx) = rpc.transaction(listed.signature).await else {
            continue;
        };
        payers.extend(tx.message.accounts.first().copied());
        for balance in &tx.meta.post_tokens {
            let place = usize::from(balance.account);
            candidates.extend(tx.message.accounts.get(place).copied());
        }
    }
    payers.sort_unstable();
    payers.dedup();
    let mut seen = std::collections::HashSet::new();
    candidates.retain(|candidate| seen.insert(*candidate));

    let mut best: [Option<Holder>; 2] = [None, None];
    for accounts in candidates.chunks(MAX_ACCOUNTS) {
        let read = rpc.read_since(accounts, 0).await.map_err(failed)?;
        for (at, account) in &read.accounts {
            let Some((mint, owner, amount)) = account.as_ref().and_then(token_account) else {
                continue;
            };
            let at = key(at)?;
            let side = match mint {
                mint if mint == pool.token_mint_a => 0,
                mint if mint == pool.token_mint_b => 1,
                _ => continue,
            };
            // A named account before any other, then the larger.
            let rank = |account: &Pubkey, amount: u64| (args.names(account), amount);
            let better = best[side]
                .as_ref()
                .is_none_or(|held| rank(&at, amount) > rank(&held.account, held.amount));
            if at != pool.token_vault_a && at != pool.token_vault_b && better {
                best[side] = Some(Holder {
                    account: at,
                    owner,
                    amount,
                });
            }
        }
    }
    let [Some(from_a), Some(from_b)] = best else {
        return Err("no holder of both tokens in the pool's history; name one".to_owned());
    };
    for named in &args.holders {
        if ![from_a.account, from_b.account].contains(&key(named)?) {
            eprintln!("{NAME}: --holder {named} is not used: not a holder, or not the largest");
        }
    }

    payers.truncate(MAX_ACCOUNTS);
    let read = rpc.read_since(&payers, 0).await.map_err(failed)?;
    let payer = read.accounts.iter().find(|(_, account)| {
        account.as_ref().is_some_and(|account| {
            account.owner == address(&SYSTEM) && account.lamports >= PAYER_LAMPORTS
        })
    });
    let (payer, _) = payer.ok_or("no wallet in the pool's history can pay the fee")?;
    Ok(([from_a, from_b], key(payer)?))
}

impl Args {
    fn names(&self, account: &Pubkey) -> bool {
        self.holders.contains(&address(account))
    }
}

/// One swap to simulate.
#[derive(Clone, Copy)]
struct Shot {
    a_to_b: bool,
    exact_in: bool,
    amount: u64,
}

/// What came of one: its row, and the amounts when the chain filled it.
struct Shown {
    slot: u64,
    row: Value,
    filled: Option<(u64, u64)>,
}

/// Runs one swap. `Ok(None)` is an answer that says nothing about the
/// quote, printed and left out: a failure of anything but the tick arrays,
/// or a swap that rounds to nothing.
async fn shoot(
    rpc: &SolanaRpc<'_>,
    setup: &Setup,
    frame: &Frame,
    depth: &Depth,
    shot: Shot,
) -> Result<Option<Shown>, String> {
    let Shot {
        a_to_b,
        exact_in,
        amount,
    } = shot;
    let (accounts, _) = setup
        .accounts(&frame.pool, a_to_b)
        .ok_or("no tick array to hand the program")?;
    let instruction = swap(setup.program, &accounts, a_to_b, exact_in, amount);
    let built = unsigned(setup.payer, &instruction).ok_or("the transaction is too long")?;
    let watch = [address(&setup.pool), address(&CLOCK)];
    let done = rpc
        .simulate(&built.bytes, &watch, frame.slot)
        .await
        .map_err(failed)?;

    let mode = if exact_in { "exact_in" } else { "exact_out" };
    let named: Vec<String> = instruction
        .accounts
        .iter()
        .map(|named| named.key.to_string())
        .collect();
    let mut row = json!({
        "a_to_b": a_to_b,
        "amount": amount.to_string(),
        "instruction": {"accounts": named, "data": STANDARD.encode(&instruction.data)},
        "mode": mode,
        "slot": done.slot,
    });
    let what = format!("{mode} {amount} a_to_b={a_to_b}");
    if let Some(refusal) = &done.refusal {
        if refusal.custom != Some((SWAP_PLACE, OUT_OF_ARRAYS)) {
            eprintln!("{NAME}: left out {what}: {}", refusal.text);
            return Ok(None);
        }
        row["error"] = json!(OUT_OF_ARRAYS);
        // A failed simulation returns no accounts, so its chain time is the
        // capture's own, some seconds early. An adaptive fee moves with time,
        // so a size just past such a pool's reach could fill at this one.
        row["chain_time"] = json!(frame.clock.unix_timestamp);
        return Ok(Some(Shown {
            slot: done.slot,
            row,
            filled: None,
        }));
    }
    let [(_, Some(pool_after)), (_, Some(clock_after))] = &done.accounts[..] else {
        return Err("the simulation returned no pool or clock".to_owned());
    };
    let end = pool(&pool_after.data).map_err(|error| error.to_string())?;
    let at = clock(&clock_after.data).map_err(|error| error.to_string())?;
    let moved = |holder: &Holder, paid: bool| {
        let place = built.keys.iter().position(|held| *held == holder.account)?;
        let amount = |balances: &[TokenBalance]| {
            let found = balances.iter().find(|b| usize::from(b.account) == place);
            found.map(|balance| balance.amount)
        };
        let (before, after) = (amount(&done.pre_tokens)?, amount(&done.post_tokens)?);
        if paid {
            after.checked_sub(before)
        } else {
            before.checked_sub(after)
        }
    };
    let [from_a, from_b] = &setup.holders;
    let (from, to) = if a_to_b {
        (from_a, from_b)
    } else {
        (from_b, from_a)
    };
    let amount_in = moved(from, false).ok_or("no input in the simulation's balances")?;
    let amount_out = moved(to, true).ok_or("no output in the simulation's balances")?;
    if amount_in == 0 || amount_out == 0 {
        eprintln!("{NAME}: left out {what}: it rounds to {amount_in} in, {amount_out} out");
        return Ok(None);
    }
    let event = traded(&done).ok_or("no Traded event in the simulation's log")?;
    let crossed = depth.crossed(a_to_b, end.tick_current_index);
    println!("{NAME}: {what}: {amount_in} in, {amount_out} out, {crossed} ticks");
    row["amount_in"] = json!(amount_in.to_string());
    row["amount_out"] = json!(amount_out.to_string());
    row["chain_time"] = json!(at.unix_timestamp);
    row["end_tick"] = json!(end.tick_current_index);
    row["event"] = json!(STANDARD.encode(event));
    row["ticks_crossed"] = json!(crossed);
    Ok(Some(Shown {
        slot: done.slot,
        row,
        filled: Some((amount_in, amount_out)),
    }))
}

/// The bytes of the log's one `Traded` event, its tag included.
fn traded(done: &Simulated) -> Option<Vec<u8>> {
    let hash = Sha256::digest(b"event:Traded");
    let tag = hash.get(..8)?;
    done.logs
        .iter()
        .filter_map(|line| line.strip_prefix("Program data: "))
        .filter_map(|text| STANDARD.decode(text).ok())
        .find(|bytes| bytes.starts_with(tag))
}

/// Why the second read is not the first, if it is not. The clock always
/// moves; of a mint, only what a swap reads is compared, since minting
/// elsewhere changes its supply.
fn changed(before: &Frame, after: &Frame) -> Option<String> {
    if before.mints != after.mints {
        return Some("a mint's fee or decimals".to_owned());
    }
    if before.clock.epoch != after.clock.epoch {
        return Some("the epoch".to_owned());
    }
    let still = |name: &str| name.starts_with("mint_") || name == "clock.bin";
    before
        .raw
        .iter()
        .zip(&after.raw)
        .find(|((name, _, was), (_, _, is))| !still(name) && was != is)
        .map(|((name, at, _), _)| format!("{name} ({at})"))
}

async fn capture(rpc: &SolanaRpc<'_>, args: &Args) -> Result<Fixture, String> {
    let (setup, first) = setup(rpc, args).await?;
    let adaptive = has_adaptive_fee(&first);
    let frame = setup.frame(rpc, adaptive, 0).await?;
    let starts = |pool: &Whirlpool| {
        HeldSet::new(pool.tick_current_index, pool.tick_spacing).map(|held| held.current())
    };
    if starts(&frame.pool) != starts(&first) {
        return Err("the pool entered another tick array during setup; run again".to_owned());
    }

    // Both directions are planned, and their holders checked, before the
    // first swap is simulated.
    let mut plans = Vec::new();
    for a_to_b in [true, false] {
        let (_, walk) = setup
            .accounts(&frame.pool, a_to_b)
            .ok_or("no tick array to hand the program")?;
        let walk: Vec<TickArrayFacade> = walk
            .into_iter()
            .map(|start| {
                let held = frame.arrays.iter().find(|(held, _)| *held == start);
                held.and_then(|(_, array)| *array)
                    .unwrap_or(TickArrayFacade {
                        start_tick_index: start,
                        ticks: [TickFacade::default(); TICK_ARRAY_SIZE],
                    })
            })
            .collect();
        let depth = sizes::depth(&frame.pool, &walk, a_to_b).ok_or("the depth does not fit")?;
        let (inputs, past) = sizes::sizes(&depth, frame.pool.fee_rate)
            .ok_or_else(|| format!("no liquidity to swap with, a_to_b={a_to_b}"))?;
        let holder = &setup.holders[usize::from(!a_to_b)];
        // A size past the reach fails before any token moves, so the
        // holder needs only the largest size meant to fill.
        let most = inputs.last().copied().unwrap_or(0);
        if holder.amount < most {
            return Err(format!(
                "{} holds {} of the {most} to swap, a_to_b={a_to_b}; name a larger --holder",
                holder.account, holder.amount
            ));
        }
        plans.push((a_to_b, depth, inputs, past));
    }

    let mut newest = frame.slot;
    let mut swaps = Vec::new();
    for (a_to_b, depth, inputs, past) in plans {
        let mut outputs = Vec::new();
        let mut refused = 0;
        for amount in inputs.into_iter().chain(past) {
            let shot = Shot {
                a_to_b,
                exact_in: true,
                amount,
            };
            if let Some(shown) = shoot(rpc, &setup, &frame, &depth, shot).await? {
                newest = newest.max(shown.slot);
                refused += usize::from(shown.filled.is_none());
                outputs.extend(shown.filled.map(|(_, out)| out));
                swaps.push(shown.row);
            }
        }
        // The outputs just seen, from the smallest to the largest, asked for
        // exactly; then twice the largest, which is past the reach.
        let largest = outputs.last().copied().unwrap_or(0);
        let filled_in = outputs.len();
        let step = (filled_in / EXACT_OUT).max(1);
        let asked = outputs.into_iter().rev().step_by(step).rev();
        let mut filled_out = 0;
        for amount in asked.chain([largest.saturating_mul(2)]) {
            let shot = Shot {
                a_to_b,
                exact_in: false,
                amount,
            };
            if let Some(shown) = shoot(rpc, &setup, &frame, &depth, shot).await? {
                newest = newest.max(shown.slot);
                filled_out += usize::from(shown.filled.is_some());
                swaps.push(shown.row);
            }
        }
        if filled_in < EXACT_IN || filled_out < EXACT_OUT || refused == 0 {
            return Err(format!(
                "only {filled_in} exact-in and {filled_out} exact-out swaps filled, \
                 and {refused} ran out of arrays, a_to_b={a_to_b}"
            ));
        }
    }

    let again = setup.frame(rpc, adaptive, newest).await?;
    if let Some(what) = changed(&frame, &again) {
        return Err(format!("{what} changed during the capture; run again"));
    }
    let arrays: Vec<Value> = setup
        .arrays
        .iter()
        .zip(&frame.arrays)
        .map(|((start, at), (_, array))| {
            let state = if array.is_some() { "present" } else { "absent" };
            json!({"address": at.to_string(), "start": start, "state": state})
        })
        .collect();
    let mint = |side: usize| {
        json!({
            "address": setup.mints[side].to_string(),
            "program": setup.token_programs[side].to_string(),
        })
    };
    let capture = json!({
        "arrays": arrays,
        "chain_time": frame.clock.unix_timestamp,
        "clock": CLOCK.to_string(),
        "epoch": frame.clock.epoch,
        "mint_a": mint(0),
        "mint_b": mint(1),
        "oracle": adaptive.then(|| setup.oracle.to_string()),
        "pool": setup.pool.to_string(),
        "program": setup.program.to_string(),
        "slot": frame.slot,
        "swaps": swaps,
    });
    let files = frame
        .raw
        .into_iter()
        .filter_map(|(name, _, bytes)| Some((name, bytes?)))
        .collect();
    Ok(Fixture { files, capture })
}

#[cfg(test)]
mod tests {
    use super::*;

    const POOL: &str = "ArisQNcbjXPJD7RgPRvysatX3xcfHPTbcTkfD8kDoZ9i";
    const HOLDER: &str = "5Sokmb48nt8aH8TnnkrAcVea4SdRqGU3qTxhRFvTHJyn";

    fn words(text: &str) -> Vec<String> {
        text.split_whitespace().map(str::to_owned).collect()
    }

    #[test]
    fn the_command_takes_a_pool_a_directory_and_holders() {
        let parsed = args(&words(&format!("{POOL} out --holder {HOLDER}"))).unwrap();
        assert_eq!(parsed.pool, Address::parse_solana(POOL).unwrap());
        assert_eq!(parsed.directory, Path::new("out"));
        assert_eq!(parsed.holders, [Address::parse_solana(HOLDER).unwrap()]);
        for bad in [
            String::new(),
            POOL.to_owned(),
            "pool out".to_owned(),
            format!("{POOL} out --holder"),
            format!("{POOL} out --other {HOLDER}"),
        ] {
            assert_eq!(args(&words(&bad)), None, "{bad}");
        }
    }
    /// A read of the captured EURC/USDC pool, as two accounts' bytes.
    fn frame() -> Frame {
        let held = crate::orca::captured::load("eurc-usdc");
        let raw = |name: &str, bytes: &[u8]| {
            let bytes = (!bytes.is_empty()).then(|| bytes.to_vec());
            (name.to_owned(), held.address, bytes)
        };
        Frame {
            slot: 1,
            raw: vec![
                raw("pool.bin", &[1]),
                raw("array_0.bin", &[]),
                raw("oracle.bin", &[1]),
                raw("mint_a.bin", &[1]),
                raw("clock.bin", &[1]),
            ],
            pool: held.pool.clone(),
            arrays: Vec::new(),
            mints: [held.mint_a.account, held.mint_b.account],
            clock: held.clock,
        }
    }

    #[test]
    fn a_capture_is_kept_only_when_nothing_a_swap_reads_moved() {
        let before = frame();
        for (place, named) in [
            (0, Some("pool.bin")),
            (1, Some("array_0.bin")),
            (2, Some("oracle.bin")),
            // A mint's supply and the clock move with no swap in the pool.
            (3, None),
            (4, None),
        ] {
            let mut after = frame();
            after.raw[place].2 = Some(vec![2]);
            let what = changed(&before, &after);
            match named {
                Some(named) => assert!(what.unwrap().starts_with(named)),
                None => assert_eq!(what, None, "{place}"),
            }
        }
        let mut after = frame();
        after.mints[1].decimals += 1;
        assert!(changed(&before, &after).is_some());
        let mut after = frame();
        after.clock.epoch += 1;
        assert!(changed(&before, &after).is_some());
        let mut after = frame();
        after.clock.slot += 1;
        assert_eq!(changed(&before, &after), None);
    }
}
