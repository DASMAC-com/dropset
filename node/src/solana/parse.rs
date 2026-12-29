//! The JSON-RPC answers, read into the client's types. Each reader takes the
//! `result` of one method and names what was missing or wrong; nothing here
//! sends a request.

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use serde_json::Value;

use super::{
    Account, AccountsRead, Block, BlockBody, ChainTx, Detail, Inner, Instruction, Listed, Position,
    Refusal, Signature, SignaturePage, Simulated, TokenBalance, TxMessage, TxMeta,
};
use crate::manifest::Address;

type Parsed<T> = Result<T, String>;

/// The most base58 digits an instruction's data can take: a transaction
/// is at most 1,232 bytes, and base58 needs about 1.37 digits a byte.
const MAX_DATA_DIGITS: usize = 1_700;

fn field<'v>(value: &'v Value, name: &str) -> Parsed<&'v Value> {
    value.get(name).ok_or_else(|| format!("no `{name}`"))
}

fn whole(value: &Value, name: &str) -> Parsed<u64> {
    field(value, name)?
        .as_u64()
        .ok_or_else(|| format!("`{name}` is not a whole number"))
}

fn text<'v>(value: &'v Value, name: &str) -> Parsed<&'v str> {
    field(value, name)?
        .as_str()
        .ok_or_else(|| format!("`{name}` is not text"))
}

fn list<'v>(value: &'v Value, name: &str) -> Parsed<&'v Vec<Value>> {
    field(value, name)?
        .as_array()
        .ok_or_else(|| format!("`{name}` is not a list"))
}

/// A list that may be missing or null, read as empty.
fn maybe_list<'v>(value: &'v Value, name: &str) -> Parsed<&'v [Value]> {
    match value.get(name) {
        None | Some(Value::Null) => Ok(&[]),
        Some(Value::Array(items)) => Ok(items),
        Some(_) => Err(format!("`{name}` is not a list")),
    }
}

fn address(text: &str) -> Parsed<Address> {
    Address::parse_solana(text).ok_or_else(|| format!("`{text}` is not a Solana address"))
}

fn signature(text: &str) -> Parsed<Signature> {
    Signature::parse(text).ok_or_else(|| format!("`{text}` is not a signature"))
}

fn small(value: &Value, what: &str) -> Parsed<u8> {
    value
        .as_u64()
        .and_then(|n| u8::try_from(n).ok())
        .ok_or_else(|| format!("{what} is not an account place"))
}

fn wholes(values: &[Value], name: &str) -> Parsed<Vec<u64>> {
    values
        .iter()
        .map(|v| {
            v.as_u64()
                .ok_or_else(|| format!("`{name}` holds a non-number"))
        })
        .collect()
}

/// `getMultipleAccounts` at base64, for `asked`, in order.
pub fn accounts(result: &Value, asked: &[Address]) -> Parsed<AccountsRead> {
    let slot = whole(field(result, "context")?, "slot")?;
    let values = list(result, "value")?;
    if values.len() != asked.len() {
        return Err(format!(
            "{} accounts for {} asked",
            values.len(),
            asked.len()
        ));
    }
    let accounts = asked
        .iter()
        .zip(values)
        .map(|(address, value)| Ok((*address, account(value)?)))
        .collect::<Parsed<_>>()?;
    Ok(AccountsRead { slot, accounts })
}

fn account(value: &Value) -> Parsed<Option<Account>> {
    if value.is_null() {
        return Ok(None);
    }
    let data = list(value, "data")?;
    let encoded = data
        .first()
        .and_then(Value::as_str)
        .ok_or("`data` holds no base64 text")?;
    let data = STANDARD
        .decode(encoded)
        .map_err(|_| "`data` is not base64".to_owned())?;
    Ok(Some(Account {
        owner: address(text(value, "owner")?)?,
        lamports: whole(value, "lamports")?,
        data,
    }))
}

/// `getSignaturesForAddress`, a page asked for `limit` at most.
pub fn signatures(result: &Value, limit: usize) -> Parsed<SignaturePage> {
    let items = result.as_array().ok_or("the result is not a list")?;
    let listed = items
        .iter()
        .map(|item| {
            Ok(Listed {
                slot: whole(item, "slot")?,
                signature: signature(text(item, "signature")?)?,
                failed: !field(item, "err")?.is_null(),
            })
        })
        .collect::<Parsed<Vec<_>>>()?;
    let next = match listed.last() {
        Some(last) if listed.len() >= limit => Some(Position {
            slot: last.slot,
            signature: last.signature,
        }),
        _ => None,
    };
    Ok(SignaturePage { listed, next })
}

/// `getBlock` at `slot`, its transactions as `detail` asked for them.
pub fn block(result: &Value, slot: u64, detail: Detail) -> Parsed<Block> {
    let body = match detail {
        Detail::Signatures => BlockBody::Signatures(
            list(result, "signatures")?
                .iter()
                .map(|s| signature(s.as_str().ok_or("a signature is not text")?))
                .collect::<Parsed<_>>()?,
        ),
        Detail::Full => BlockBody::Full(
            list(result, "transactions")?
                .iter()
                .enumerate()
                .map(|(index, tx)| {
                    let index = u32::try_from(index).map_err(|_| "too many transactions")?;
                    chain_tx(tx, slot, Some(index))
                })
                .collect::<Parsed<_>>()?,
        ),
    };
    Ok(Block {
        slot,
        parent: whole(result, "parentSlot")?,
        time: field(result, "blockTime")?.as_i64(),
        body,
    })
}

/// `getTransaction` at `json`: its own slot, and no place in the block.
pub fn transaction(result: &Value) -> Parsed<ChainTx> {
    chain_tx(result, whole(result, "slot")?, None)
}

/// One `{ transaction, meta }` pair at the `json` encoding.
fn chain_tx(value: &Value, slot: u64, index: Option<u32>) -> Parsed<ChainTx> {
    let tx = field(value, "transaction")?;
    let meta = field(value, "meta")?;
    let first = list(tx, "signatures")?
        .first()
        .and_then(Value::as_str)
        .ok_or("no signature")?;
    let message = field(tx, "message")?;
    let mut accounts = list(message, "accountKeys")?
        .iter()
        .map(|key| address(key.as_str().ok_or("an account key is not text")?))
        .collect::<Parsed<Vec<_>>>()?;
    if let Some(loaded) = meta.get("loadedAddresses") {
        for side in ["writable", "readonly"] {
            for key in maybe_list(loaded, side)? {
                accounts.push(address(key.as_str().ok_or("a loaded key is not text")?)?);
            }
        }
    }
    let inner = maybe_list(meta, "innerInstructions")?
        .iter()
        .map(|set| {
            Ok(Inner {
                index: small(field(set, "index")?, "an inner set's index")?,
                instructions: instructions(list(set, "instructions")?)?,
            })
        })
        .collect::<Parsed<_>>()?;
    let logs = maybe_list(meta, "logMessages")?
        .iter()
        .map(|line| Ok(line.as_str().ok_or("a log line is not text")?.to_owned()))
        .collect::<Parsed<_>>()?;
    Ok(ChainTx {
        slot,
        index,
        signature: signature(first)?,
        failed: !field(meta, "err")?.is_null(),
        message: TxMessage {
            accounts,
            instructions: instructions(list(message, "instructions")?)?,
        },
        meta: TxMeta {
            fee: whole(meta, "fee")?,
            logs,
            inner,
            pre_balances: wholes(list(meta, "preBalances")?, "preBalances")?,
            post_balances: wholes(list(meta, "postBalances")?, "postBalances")?,
            pre_tokens: tokens(maybe_list(meta, "preTokenBalances")?)?,
            post_tokens: tokens(maybe_list(meta, "postTokenBalances")?)?,
        },
        received: None,
    })
}

fn instructions(items: &[Value]) -> Parsed<Vec<Instruction>> {
    items
        .iter()
        .map(|item| {
            let data = text(item, "data")?;
            // Decoding costs the square of the text's length, so longer
            // text than any instruction's is refused first.
            if data.len() > MAX_DATA_DIGITS {
                return Err("an instruction's data is longer than a transaction".to_owned());
            }
            let data = bs58::decode(data)
                .into_vec()
                .map_err(|_| "an instruction's data is not base58".to_owned())?;
            Ok(Instruction {
                program: small(field(item, "programIdIndex")?, "a program index")?,
                accounts: list(item, "accounts")?
                    .iter()
                    .map(|a| small(a, "an instruction account"))
                    .collect::<Parsed<_>>()?,
                data,
            })
        })
        .collect()
}

fn tokens(items: &[Value]) -> Parsed<Vec<TokenBalance>> {
    items
        .iter()
        .map(|item| {
            let amount = text(field(item, "uiTokenAmount")?, "amount")?;
            Ok(TokenBalance {
                account: small(field(item, "accountIndex")?, "a token account index")?,
                mint: address(text(item, "mint")?)?,
                owner: item
                    .get("owner")
                    .and_then(Value::as_str)
                    .map(address)
                    .transpose()?,
                amount: amount
                    .parse()
                    .map_err(|_| format!("`{amount}` is not a raw amount"))?,
            })
        })
        .collect()
}

/// `simulateTransaction`, with the accounts at `watch` after it. A success
/// without the token balances, which older node software leaves out, is
/// refused: the swap's amounts are read from them.
pub fn simulated(result: &Value, watch: &[Address]) -> Parsed<Simulated> {
    let value = field(result, "value")?;
    let mut simulated = Simulated {
        slot: whole(field(result, "context")?, "slot")?,
        refusal: refusal(field(value, "err")?),
        logs: maybe_list(value, "logs")?
            .iter()
            .map(|line| Ok(line.as_str().ok_or("a log line is not text")?.to_owned()))
            .collect::<Parsed<_>>()?,
        accounts: Vec::new(),
        pre_tokens: Vec::new(),
        post_tokens: Vec::new(),
    };
    if simulated.refusal.is_none() {
        let found = list(value, "accounts")?;
        if found.len() != watch.len() {
            return Err(format!(
                "{} accounts for {} watched",
                found.len(),
                watch.len()
            ));
        }
        simulated.accounts = watch
            .iter()
            .zip(found)
            .map(|(address, value)| Ok((*address, account(value)?)))
            .collect::<Parsed<_>>()?;
        simulated.pre_tokens = tokens(list(value, "preTokenBalances")?)?;
        simulated.post_tokens = tokens(list(value, "postTokenBalances")?)?;
    }
    Ok(simulated)
}

/// A transaction's error, `None` for a null one.
fn refusal(error: &Value) -> Option<Refusal> {
    if error.is_null() {
        return None;
    }
    let failed = error.get("InstructionError");
    let place = failed.and_then(|f| f.get(0)).and_then(Value::as_u64);
    let code = failed
        .and_then(|f| f.get(1))
        .and_then(|f| f.get("Custom"))
        .and_then(Value::as_u64);
    Some(Refusal {
        custom: place.zip(code),
        text: error.to_string(),
    })
}
