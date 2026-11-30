// cspell:word Upgradeab

//! Capture the fixtures `tests/orca_quote_exactness.rs` replays: each tracked
//! Orca Whirlpool's accounts at one slot, and what mainnet's own Whirlpool
//! program returned for a ladder of simulated swaps against that state
//! (`feeds/tests/fixtures/orca_quote/`).
//!
//! ```sh
//! cargo run -p dropset-feeds --features orca --example capture_orca_swaps -- \
//!   [--rpc <url>] [--out feeds/tests/fixtures/orca_quote] \
//!   [--pool eurc_usdc|tgbp_usdc] [--holder <mint>=<owner>]...
//! ```
//!
//! Per pool:
//!
//! 1. One `getMultipleAccounts` reads the pool, the five tick arrays the SDK
//!    quotes over (the current one and two either side), the `Oracle` PDA,
//!    both mints, the Clock sysvar and the swapping owners' token accounts.
//! 2. Each swap is one `simulateTransaction` with `sigVerify: false`: an
//!    idempotent associated-token-account create for the output mint, then a
//!    `swap_v2`, exact in, no price limit, authorized (unverified) by an owner
//!    of the input token. The amounts in and out are the swap's own token
//!    transfers into and out of the pool's vaults, read from the simulation's
//!    parsed inner instructions, so a holder's balance moving meanwhile cannot
//!    skew them; the pool's post-state records the tick the swap ended on.
//! 3. A second `getMultipleAccounts` rereads the set. The capture is kept only
//!    if the pool, tick arrays and oracle are byte-identical in both reads, so
//!    every simulation ran against the state the files hold: a pool's fee
//!    growth only ever increases, so identical bytes at both ends mean no swap
//!    landed between them. The Whirlpool program's deploy slot is read again
//!    too, so an upgrade mid-capture also refuses it.
//!
//! The input owner is found in the pool's own recent history: the owner with
//! the largest post-balance of the input mint in a recent successful
//! transaction, the pool's vaults aside, with that transaction's fee payer
//! paying the simulated fee. Signatures are unverified, so the owner need not
//! be a wallet. `--holder` names the owner for one mint instead (repeatable),
//! for when recent history holds too little to cross a tick; the fee is still
//! paid by the wallet the search found, or by the named owner when the search
//! found none. `--pool` captures one pool only. Swap sizes are powers of ten
//! of the token's whole unit up to that balance, plus the balance itself; a
//! size past the three tick arrays a `swap_v2` takes is kept, recorded with
//! the program's error.
//!
//! A `--rpc` URL carrying a key in its query can appear in a transport
//! error's message on stderr; it is never written to the fixtures.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::time::Duration;

use anyhow::{bail, ensure, Context, Result};
use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine as _;
use orca_whirlpools_client::{
    get_oracle_address, get_tick_array_address, SwapV2, SwapV2InstructionArgs, Whirlpool,
    WHIRLPOOL_ID,
};
use orca_whirlpools_core::{
    get_tick_array_start_tick_index, MAX_SQRT_PRICE, MIN_SQRT_PRICE, TICK_ARRAY_SIZE,
};
use serde_json::{json, Value};
use solana_client::nonblocking::rpc_client::RpcClient;
use solana_client::rpc_request::RpcRequest;
use solana_instruction::{AccountMeta, Instruction};
use solana_pubkey::Pubkey;

const PUBLIC_RPC: &str = "https://api.mainnet-beta.solana.com";
const POOLS: [(&str, &str); 2] = [
    ("eurc_usdc", "ArisQNcbjXPJD7RgPRvysatX3xcfHPTbcTkfD8kDoZ9i"),
    ("tgbp_usdc", "9aJrewHLYMjXiZK5u2UU4aWi4R3jFGtoKJJo4AaHYyjt"),
];
const CLOCK: Pubkey = Pubkey::from_str_const("SysvarC1ock11111111111111111111111111111111");
const MEMO: Pubkey = Pubkey::from_str_const("MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr");
const ATA: Pubkey = Pubkey::from_str_const("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL");
const SYSTEM: Pubkey = Pubkey::from_str_const("11111111111111111111111111111111");
const LOADER_V3: Pubkey = Pubkey::from_str_const("BPFLoaderUpgradeab1e11111111111111111111111");
/// Offset of the amount in an SPL token account.
const TOKEN_AMOUNT: usize = 64;
/// Offset of `decimals` in an SPL mint.
const MINT_DECIMALS: usize = 44;
/// The Clock sysvar's `slot` field, and its `unix_timestamp`, which follows
/// `slot`, `epoch_start_timestamp`, `epoch` and `leader_schedule_epoch`.
const CLOCK_SLOT: std::ops::Range<usize> = 0..8;
const CLOCK_UNIX_TIMESTAMP: std::ops::Range<usize> = 32..40;
/// The Whirlpool program's `TickArraySequenceInvalidIndex`: the swap ran past
/// the tick arrays it was given.
const EXHAUSTED: u32 = 6038;
/// How many recent pool transactions to search for a holder.
const HISTORY: usize = 100;

/// One read of an account: its owner and raw data, or absent.
type Read = Option<(Pubkey, Vec<u8>)>;

struct Rpc(RpcClient);

impl Rpc {
    /// One JSON-RPC call, retried with backoff on a rate limit: the public
    /// endpoint throttles per method.
    async fn call(&self, request: RpcRequest, params: Value) -> Result<Value> {
        let mut wait = Duration::from_millis(500);
        for _ in 0..6 {
            match self.0.send::<Value>(request, params.clone()).await {
                Ok(value) => {
                    tokio::time::sleep(Duration::from_millis(200)).await;
                    return Ok(value);
                }
                Err(err) if err.to_string().contains("429") => {
                    tokio::time::sleep(wait).await;
                    wait *= 2;
                }
                Err(err) => return Err(err).context(format!("{request}")),
            }
        }
        bail!("{request}: still rate-limited after retries")
    }

    /// Reads `keys` at one slot, never older than `min_slot`.
    async fn accounts(&self, keys: &[Pubkey], min_slot: u64) -> Result<(u64, Vec<Read>)> {
        let keys: Vec<String> = keys.iter().map(Pubkey::to_string).collect();
        let reply = self
            .call(
                RpcRequest::GetMultipleAccounts,
                json!([keys, {
                    "encoding": "base64",
                    "commitment": "confirmed",
                    "minContextSlot": min_slot,
                }]),
            )
            .await?;
        let slot = reply["context"]["slot"]
            .as_u64()
            .context("no context slot")?;
        let reads = reply["value"]
            .as_array()
            .context("no account list")?
            .iter()
            .map(decode_account)
            .collect::<Result<_>>()?;
        Ok((slot, reads))
    }
}

fn decode_account(value: &Value) -> Result<Read> {
    if value.is_null() {
        return Ok(None);
    }
    let owner: Pubkey = value["owner"].as_str().context("no owner")?.parse()?;
    let data = B64.decode(value["data"][0].as_str().context("no data")?)?;
    Ok(Some((owner, data)))
}

fn token_amount(read: &Read) -> u64 {
    read.as_ref().map_or(0, |(_, data)| {
        u64::from_le_bytes(data[TOKEN_AMOUNT..TOKEN_AMOUNT + 8].try_into().unwrap())
    })
}

fn ata(owner: &Pubkey, mint: &Pubkey, token_program: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(
        &[owner.as_ref(), token_program.as_ref(), mint.as_ref()],
        &ATA,
    )
    .0
}

/// The owner of a token account holding `mint`, that account, and the wallet
/// that pays the simulated fee: a recent fee payer of the pool, or, for an
/// owner named with `--holder` when the pool's history offers none, the owner
/// itself.
struct Holder {
    owner: Pubkey,
    account: Pubkey,
    payer: Pubkey,
}

/// The owner, among the pool's recent successful transactions, holding the
/// most of `mint` afterwards, the pool itself aside, paired with that
/// transaction's fee payer. The owner need not be a wallet: with signatures
/// unverified any owner can authorize a simulated transfer.
/// `None` when no such owner appears in the history; an RPC failure is an
/// error, never a `None`.
async fn find_holder(rpc: &Rpc, pool: &Pubkey, mint: &Pubkey) -> Result<Option<Holder>> {
    let sigs = rpc
        .call(
            RpcRequest::GetSignaturesForAddress,
            json!([pool.to_string(), {"limit": HISTORY, "commitment": "confirmed"}]),
        )
        .await?;
    let mut best: Option<(u64, Holder)> = None;
    for sig in sigs.as_array().context("no signature list")? {
        if !sig["err"].is_null() {
            continue;
        }
        let reply = rpc
            .call(
                RpcRequest::GetTransaction,
                json!([sig["signature"], {
                    "encoding": "json",
                    "commitment": "confirmed",
                    "maxSupportedTransactionVersion": 0,
                }]),
            )
            .await;
        // A transaction in a version newer than 0 is refused with -32015;
        // its key layout is not one this search reads, so it is passed over.
        let tx = match reply {
            Err(err) if format!("{err:#}").contains("-32015") => continue,
            other => other?,
        };
        let mut keys: Vec<&str> = Vec::new();
        for list in [
            &tx["transaction"]["message"]["accountKeys"],
            &tx["meta"]["loadedAddresses"]["writable"],
            &tx["meta"]["loadedAddresses"]["readonly"],
        ] {
            keys.extend(
                list.as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(Value::as_str),
            );
        }
        let Some(payer) = keys.first().copied() else {
            continue;
        };
        for bal in tx["meta"]["postTokenBalances"]
            .as_array()
            .into_iter()
            .flatten()
        {
            let Some(owner) = bal["owner"].as_str() else {
                continue;
            };
            if bal["mint"].as_str() != Some(&mint.to_string()) || owner == pool.to_string() {
                continue;
            }
            let amount: u64 = bal["uiTokenAmount"]["amount"]
                .as_str()
                .unwrap_or("0")
                .parse()?;
            let index = bal["accountIndex"].as_u64().context("no account index")? as usize;
            let account: Pubkey = keys
                .get(index)
                .context("account index out of range")?
                .parse()?;
            if best.as_ref().is_none_or(|(held, _)| amount > *held) {
                let holder = Holder {
                    owner: owner.parse()?,
                    account,
                    payer: payer.parse()?,
                };
                best = Some((amount, holder));
            }
        }
    }
    Ok(best.map(|(_, holder)| holder))
}

/// The largest account for `mint` of an owner named on the command line, the
/// owner paying its own fee until the caller finds a recent fee payer.
async fn named_holder(rpc: &Rpc, owner: Pubkey, mint: &Pubkey) -> Result<Holder> {
    let reply = rpc
        .call(
            RpcRequest::GetTokenAccountsByOwner,
            json!([owner.to_string(), {"mint": mint.to_string()}, {"encoding": "base64"}]),
        )
        .await?;
    let mut best: Option<(u64, Pubkey)> = None;
    for entry in reply["value"].as_array().context("no token account list")? {
        let read = decode_account(&entry["account"])?;
        let amount = token_amount(&read);
        if best.is_none_or(|(held, _)| amount > held) {
            best = Some((
                amount,
                entry["pubkey"].as_str().context("no pubkey")?.parse()?,
            ));
        }
    }
    let (_, account) = best.with_context(|| format!("{owner} holds no {mint}"))?;
    Ok(Holder {
        owner,
        account,
        payer: owner,
    })
}

/// Appends `n` in the compact-u16 encoding a transaction uses for lengths.
fn short_vec(out: &mut Vec<u8>, mut n: usize) {
    loop {
        let byte = (n & 0x7f) as u8;
        n >>= 7;
        if n == 0 {
            out.push(byte);
            return;
        }
        out.push(byte | 0x80);
    }
}

/// A legacy transaction paid by `payer`, its signatures left zero and its
/// blockhash zero: the simulation skips the one and replaces the other.
fn unsigned_transaction(payer: &Pubkey, instructions: &[Instruction]) -> Result<Vec<u8>> {
    // Every key with its signer / writable flags merged across uses.
    let mut flags: BTreeMap<Pubkey, (bool, bool)> = BTreeMap::new();
    flags.insert(*payer, (true, true));
    for ix in instructions {
        flags.entry(ix.program_id).or_insert((false, false));
        for meta in &ix.accounts {
            let entry = flags.entry(meta.pubkey).or_insert((false, false));
            entry.0 |= meta.is_signer;
            entry.1 |= meta.is_writable;
        }
    }
    // The payer leads; then signers, writable before read-only; then the
    // writable and read-only non-signers.
    let mut keys = vec![*payer];
    for (signer, writable) in [(true, true), (true, false), (false, true), (false, false)] {
        keys.extend(
            flags
                .iter()
                .filter(|(k, f)| *k != payer && **f == (signer, writable))
                .map(|(k, _)| *k),
        );
    }
    let signers = flags.values().filter(|f| f.0).count();
    let readonly_signed = flags.values().filter(|f| f.0 && !f.1).count();
    let readonly_unsigned = flags.values().filter(|f| !f.0 && !f.1).count();
    let index = |key: &Pubkey| keys.iter().position(|k| k == key).unwrap() as u8;

    let mut message = vec![
        signers as u8,
        readonly_signed as u8,
        readonly_unsigned as u8,
    ];
    short_vec(&mut message, keys.len());
    for key in &keys {
        message.extend_from_slice(key.as_ref());
    }
    message.extend_from_slice(&[0; 32]);
    short_vec(&mut message, instructions.len());
    for ix in instructions {
        message.push(index(&ix.program_id));
        short_vec(&mut message, ix.accounts.len());
        message.extend(ix.accounts.iter().map(|m| index(&m.pubkey)));
        short_vec(&mut message, ix.data.len());
        message.extend_from_slice(&ix.data);
    }
    let mut tx = Vec::new();
    short_vec(&mut tx, signers);
    tx.extend(std::iter::repeat_n(0, 64 * signers));
    tx.extend(message);
    Ok(tx)
}

/// Where a pool's accounts sit, and the order they are read in.
struct Layout {
    pool: Pubkey,
    state: Whirlpool,
    tick_arrays: Vec<(i32, Pubkey)>,
    oracle: Pubkey,
    token_programs: [Pubkey; 2],
    holders: [Holder; 2],
    output_atas: [Pubkey; 2],
}

impl Layout {
    /// The keys whose bytes must not move across the capture: pool, five tick
    /// arrays, oracle.
    fn pinned(&self) -> Vec<Pubkey> {
        let mut keys = vec![self.pool];
        keys.extend(self.tick_arrays.iter().map(|(_, k)| *k));
        keys.push(self.oracle);
        keys
    }

    /// Everything read: the pinned keys, then both mints, the clock, and each
    /// holder's input account and output ATA.
    fn read_set(&self) -> Vec<Pubkey> {
        let mut keys = self.pinned();
        keys.extend([self.state.token_mint_a, self.state.token_mint_b, CLOCK]);
        for side in 0..2 {
            keys.extend([self.holders[side].account, self.output_atas[side]]);
        }
        keys
    }

    /// The `swap_v2` for `amount` of the side's input token, preceded by an
    /// idempotent create of the holder's output ATA.
    fn swap(&self, a_to_b: bool, amount: u64) -> Vec<Instruction> {
        let side = usize::from(!a_to_b);
        let holder = &self.holders[side];
        let (account_a, account_b) = if a_to_b {
            (holder.account, self.output_atas[side])
        } else {
            (self.output_atas[side], holder.account)
        };
        let (out_mint, out_program) = if a_to_b {
            (self.state.token_mint_b, self.token_programs[1])
        } else {
            (self.state.token_mint_a, self.token_programs[0])
        };
        // The current tick array, then the next two in the swap's direction.
        let current = self.tick_arrays[2].1;
        let (next, after) = if a_to_b {
            (self.tick_arrays[1].1, self.tick_arrays[0].1)
        } else {
            (self.tick_arrays[3].1, self.tick_arrays[4].1)
        };
        let create_ata = Instruction {
            program_id: ATA,
            accounts: vec![
                AccountMeta::new(holder.payer, true),
                AccountMeta::new(self.output_atas[side], false),
                AccountMeta::new_readonly(holder.owner, false),
                AccountMeta::new_readonly(out_mint, false),
                AccountMeta::new_readonly(SYSTEM, false),
                AccountMeta::new_readonly(out_program, false),
            ],
            data: vec![1],
        };
        let swap = SwapV2 {
            token_program_a: self.token_programs[0],
            token_program_b: self.token_programs[1],
            memo_program: MEMO,
            token_authority: holder.owner,
            whirlpool: self.pool,
            token_mint_a: self.state.token_mint_a,
            token_mint_b: self.state.token_mint_b,
            token_owner_account_a: account_a,
            token_vault_a: self.state.token_vault_a,
            token_owner_account_b: account_b,
            token_vault_b: self.state.token_vault_b,
            tick_array0: current,
            tick_array1: next,
            tick_array2: after,
            oracle: self.oracle,
        }
        .instruction(SwapV2InstructionArgs {
            amount,
            other_amount_threshold: 0,
            sqrt_price_limit: if a_to_b {
                MIN_SQRT_PRICE
            } else {
                MAX_SQRT_PRICE
            },
            amount_specified_is_input: true,
            a_to_b,
            remaining_accounts_info: None,
        });
        vec![create_ata, swap]
    }
}

/// Powers of ten of the token's whole unit up to `balance`, then `balance`.
fn ladder(decimals: u8, balance: u64) -> Vec<u64> {
    let mut sizes = Vec::new();
    let mut size = 10u64.pow(u32::from(decimals));
    while size < balance {
        sizes.push(size);
        size = size.saturating_mul(10);
    }
    if balance > 0 {
        sizes.push(balance);
    }
    sizes
}

/// The amount of the swap's token transfer into or out of `vault`, from the
/// simulation's parsed inner instructions of instruction 1 (the `swap_v2`).
fn vault_transfer(value: &Value, vault: &Pubkey, inbound: bool) -> Result<u64> {
    let vault = vault.to_string();
    let end = if inbound { "destination" } else { "source" };
    let mut found = Vec::new();
    for group in value["innerInstructions"]
        .as_array()
        .context("no inner instructions")?
    {
        if group["index"].as_u64() != Some(1) {
            continue;
        }
        for ix in group["instructions"].as_array().into_iter().flatten() {
            let parsed = &ix["parsed"];
            if !matches!(
                parsed["type"].as_str(),
                Some("transfer" | "transferChecked")
            ) {
                continue;
            }
            let info = &parsed["info"];
            if info[end].as_str() != Some(vault.as_str()) {
                continue;
            }
            let amount = info["tokenAmount"]["amount"]
                .as_str()
                .or(info["amount"].as_str());
            found.push(
                amount
                    .context("transfer without an amount")?
                    .parse::<u64>()?,
            );
        }
    }
    ensure!(
        found.len() == 1,
        "expected one transfer {end} {vault}, saw {found:?}"
    );
    Ok(found[0])
}

async fn simulate(
    rpc: &Rpc,
    layout: &Layout,
    a_to_b: bool,
    amount: u64,
    min_slot: u64,
) -> Result<Value> {
    let side = usize::from(!a_to_b);
    let holder = &layout.holders[side];
    let tx = unsigned_transaction(&holder.payer, &layout.swap(a_to_b, amount))?;
    let watched = [layout.pool, CLOCK];
    let reply = rpc
        .call(
            RpcRequest::SimulateTransaction,
            json!([B64.encode(tx), {
                "encoding": "base64",
                "sigVerify": false,
                "replaceRecentBlockhash": true,
                "commitment": "confirmed",
                "minContextSlot": min_slot,
                "innerInstructions": true,
                "accounts": {
                    "encoding": "base64",
                    "addresses": watched.iter().map(Pubkey::to_string).collect::<Vec<_>>(),
                },
            }]),
        )
        .await?;
    let slot = reply["context"]["slot"]
        .as_u64()
        .context("no context slot")?;
    let value = &reply["value"];
    let mut record = json!({
        "a_to_b": a_to_b,
        "amount": amount,
        "simulation_slot": slot,
    });
    if !value["err"].is_null() {
        let logs = value["logs"].as_array().cloned().unwrap_or_default();
        let tail: Vec<Value> = logs.iter().rev().take(3).rev().cloned().collect();
        record["error"] = json!({"err": value["err"], "log_tail": tail});
        return Ok(record);
    }
    let post: Vec<Read> = value["accounts"]
        .as_array()
        .context("no post-state accounts")?
        .iter()
        .map(decode_account)
        .collect::<Result<_>>()?;
    let (vault_in, vault_out) = if a_to_b {
        (layout.state.token_vault_a, layout.state.token_vault_b)
    } else {
        (layout.state.token_vault_b, layout.state.token_vault_a)
    };
    let amount_in = vault_transfer(value, &vault_in, true)?;
    let amount_out = vault_transfer(value, &vault_out, false)?;
    let pool_after = Whirlpool::from_bytes(&post[0].as_ref().context("pool absent after swap")?.1)?;
    let clock = &post[1].as_ref().context("clock absent")?.1;
    record["amount_in"] = json!(amount_in);
    record["amount_out"] = json!(amount_out);
    record["clock_slot"] = json!(u64::from_le_bytes(clock[CLOCK_SLOT].try_into()?));
    record["clock_unix_timestamp"] =
        json!(i64::from_le_bytes(clock[CLOCK_UNIX_TIMESTAMP].try_into()?));
    record["post_tick_current_index"] = json!(pool_after.tick_current_index);
    record["post_sqrt_price"] = json!(pool_after.sqrt_price.to_string());
    Ok(record)
}

/// The slot the Whirlpool program was last deployed at, from its program data
/// account's header, read at a slot no older than `min_slot`.
async fn program_deploy_slot(rpc: &Rpc, min_slot: u64) -> Result<u64> {
    let (_, reads) = rpc.accounts(&[WHIRLPOOL_ID], min_slot).await?;
    let (owner, data) = reads[0].clone().context("Whirlpool program absent")?;
    ensure!(
        owner == LOADER_V3,
        "Whirlpool program not upgradeable-loader owned"
    );
    let programdata = Pubkey::try_from(&data[4..36])?;
    let reply = rpc
        .call(
            RpcRequest::GetAccountInfo,
            json!([programdata.to_string(), {
                "encoding": "base64",
                "commitment": "confirmed",
                "minContextSlot": min_slot,
                "dataSlice": {"offset": 0, "length": 12},
            }]),
        )
        .await?;
    let header = B64.decode(
        reply["value"]["data"][0]
            .as_str()
            .context("no program data")?,
    )?;
    Ok(u64::from_le_bytes(header[4..12].try_into()?))
}

async fn capture(
    rpc: &Rpc,
    name: &str,
    pool: Pubkey,
    named: &BTreeMap<String, Pubkey>,
    out: &Path,
) -> Result<()> {
    let (_, first) = rpc.accounts(&[pool], 0).await?;
    let (owner, data) = first[0].clone().context("pool absent")?;
    ensure!(owner == WHIRLPOOL_ID, "{pool} is not a Whirlpool");
    let state = Whirlpool::from_bytes(&data)?;
    let (_, mints) = rpc
        .accounts(&[state.token_mint_a, state.token_mint_b], 0)
        .await?;
    let token_programs = [
        mints[0].as_ref().context("mint A absent")?.0,
        mints[1].as_ref().context("mint B absent")?.0,
    ];

    let start = get_tick_array_start_tick_index(state.tick_current_index, state.tick_spacing);
    let width = i32::from(state.tick_spacing) * TICK_ARRAY_SIZE as i32;
    let tick_arrays = (-2..=2)
        .map(|i| {
            let index = start + i * width;
            Ok((index, get_tick_array_address(&pool, index, None)?.0))
        })
        .collect::<Result<Vec<_>>>()?;
    let oracle = get_oracle_address(&pool, None)?.0;

    let mut holders = Vec::new();
    for mint in [&state.token_mint_a, &state.token_mint_b] {
        let found = find_holder(rpc, &pool, mint).await?;
        holders.push(match (named.get(&mint.to_string()), found) {
            // The named owner's account, the fee paid by a wallet the history
            // search proved holds SOL when it found one, else by the owner.
            (Some(owner), Some(found)) => Holder {
                payer: found.payer,
                ..named_holder(rpc, *owner, mint).await?
            },
            (Some(owner), None) => named_holder(rpc, *owner, mint).await?,
            (None, Some(found)) => found,
            (None, None) => {
                bail!("no owner of {mint} in {pool}'s recent history; pass --holder {mint}=<owner>")
            }
        });
    }
    let holders: [Holder; 2] = holders.try_into().ok().unwrap();
    let output_atas = [
        ata(&holders[0].owner, &state.token_mint_b, &token_programs[1]),
        ata(&holders[1].owner, &state.token_mint_a, &token_programs[0]),
    ];
    let layout = Layout {
        pool,
        state,
        tick_arrays,
        oracle,
        token_programs,
        holders,
        output_atas,
    };
    let deploy_slot = program_deploy_slot(rpc, 0).await?;

    let keys = layout.read_set();
    let (slot, reads) = rpc.accounts(&keys, 0).await?;
    let state = Whirlpool::from_bytes(&reads[0].as_ref().context("pool absent")?.1)?;
    ensure!(
        get_tick_array_start_tick_index(state.tick_current_index, state.tick_spacing) == start,
        "{name}: the current tick array moved during setup; re-run"
    );
    let pre: BTreeMap<Pubkey, Read> = keys.iter().copied().zip(reads.iter().cloned()).collect();
    let decimals = |mint: &Pubkey| pre[mint].as_ref().map_or(0, |(_, d)| d[MINT_DECIMALS]);

    let mut swaps = Vec::new();
    let mut filled = [0usize; 2];
    let mut max_slot = slot;
    for a_to_b in [true, false] {
        let side = usize::from(!a_to_b);
        let mint = if a_to_b {
            layout.state.token_mint_a
        } else {
            layout.state.token_mint_b
        };
        let balance = token_amount(&pre[&layout.holders[side].account]);
        for amount in ladder(decimals(&mint), balance) {
            let record = simulate(rpc, &layout, a_to_b, amount, slot).await?;
            max_slot = max_slot.max(record["simulation_slot"].as_u64().unwrap_or(slot));
            // A failure is kept only when it is the Whirlpool program running
            // out of tick arrays, which the quote must reproduce; any other
            // (the holder short of the amount, say) says nothing about it.
            let failure = &record["error"]["err"]["InstructionError"];
            if !record["error"].is_null() && failure[1]["Custom"] != json!(EXHAUSTED) {
                println!("{name} dropped {record}");
                continue;
            }
            println!("{name} {record}");
            filled[side] += usize::from(record["error"].is_null());
            swaps.push(record);
        }
    }
    // A side whose every swap was dropped (an owner with no SOL for the fee,
    // say) would write a manifest with nothing to compare.
    ensure!(
        filled.iter().all(|&n| n > 0),
        "{name}: a direction kept no filled swap ({filled:?} for a-to-b, b-to-a); see the dropped lines"
    );

    let (slot_after, after) = rpc.accounts(&layout.pinned(), max_slot).await?;
    for (key, read) in layout.pinned().iter().zip(&after) {
        ensure!(
            &pre[key] == read,
            "{name}: {key} changed during the capture; re-run"
        );
    }
    // The program itself must not have been upgraded mid-capture either.
    ensure!(
        program_deploy_slot(rpc, slot_after).await? == deploy_slot,
        "{name}: the Whirlpool program was redeployed during the capture; re-run"
    );

    let dir = out.join(name);
    std::fs::create_dir_all(&dir)?;
    let mut files = Vec::new();
    let mut write = |file: String, key: &Pubkey| -> Result<Value> {
        let Some((owner, data)) = &pre[key] else {
            return Ok(Value::Null);
        };
        std::fs::write(dir.join(&file), data)?;
        files.push(file.clone());
        Ok(json!({"file": file, "owner": owner.to_string()}))
    };
    let whirlpool = write("whirlpool.bin".into(), &pool)?;
    let mint_a = write("mint_a.bin".into(), &layout.state.token_mint_a)?;
    let mint_b = write("mint_b.bin".into(), &layout.state.token_mint_b)?;
    let oracle_file = write("oracle.bin".into(), &oracle)?;
    let mut arrays = Vec::new();
    for (index, key) in &layout.tick_arrays {
        let file = write(format!("tick_array_{index}.bin"), key)?;
        arrays
            .push(json!({"start_tick_index": index, "address": key.to_string(), "account": file}));
    }
    let clock = &pre[&CLOCK].as_ref().context("clock absent")?.1;
    let manifest = json!({
        "pool": pool.to_string(),
        "slot": slot,
        "slot_reread": slot_after,
        "unix_timestamp": i64::from_le_bytes(clock[CLOCK_UNIX_TIMESTAMP].try_into()?),
        "whirlpool_program_deploy_slot": deploy_slot,
        "whirlpool": whirlpool,
        "mint_a": {"address": layout.state.token_mint_a.to_string(), "account": mint_a},
        "mint_b": {"address": layout.state.token_mint_b.to_string(), "account": mint_b},
        "oracle": {"address": oracle.to_string(), "account": oracle_file},
        "tick_arrays": arrays,
        "holders": layout.holders.iter().map(|h| json!({
            "owner": h.owner.to_string(),
            "account": h.account.to_string(),
            "fee_payer": h.payer.to_string(),
        })).collect::<Vec<_>>(),
        "swaps": swaps,
    });
    std::fs::write(
        dir.join("capture.json"),
        serde_json::to_string_pretty(&manifest)? + "\n",
    )?;
    println!(
        "{name}: slot {slot}, reread at {slot_after}, wrote {}",
        files.join(" ")
    );
    Ok(())
}

#[tokio::main]
async fn main() -> Result<()> {
    let mut rpc_url = PUBLIC_RPC.to_string();
    let mut out = PathBuf::from("feeds/tests/fixtures/orca_quote");
    let mut named: BTreeMap<String, Pubkey> = BTreeMap::new();
    let mut only: Option<String> = None;
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        let mut value = || args.next().with_context(|| format!("{arg} needs a value"));
        match arg.as_str() {
            "--rpc" => rpc_url = value()?,
            "--out" => out = value()?.into(),
            "--holder" => {
                let pair = value()?;
                let (mint, owner) = pair
                    .split_once('=')
                    .context("--holder takes <mint>=<owner>")?;
                named.insert(mint.to_string(), owner.parse()?);
            }
            "--pool" => only = Some(value()?),
            other => bail!("unknown argument {other}"),
        }
    }
    let rpc = Rpc(RpcClient::new(rpc_url));
    for (name, pool) in POOLS {
        if only.as_deref().is_some_and(|only| only != name) {
            continue;
        }
        capture(&rpc, name, pool.parse()?, &named, &out).await?;
    }
    Ok(())
}
