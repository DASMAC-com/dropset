//! The history probe: whether each RPC entry serves a program's history
//! back to its first transaction. Each entry is asked alone, with no
//! failover, so one that cannot is named.

use super::rpc::{block_call, block_read, signatures_call, Fail, SolanaRpc, MAX_PAGE};
use super::{parse, BlockBody, BlockRead, Detail, Position};
use crate::manifest::Address;
use crate::secrets::RpcEndpoint;

/// One entry's answer: the program's oldest signature and its slot, as the
/// entry listed it, its block read too; or why the entry is refused for
/// history.
#[derive(Debug)]
pub struct Verdict<'a> {
    pub entry: &'a RpcEndpoint,
    pub served: Result<Position, String>,
}

/// Asks every entry, in order, for `program`'s oldest signature and that
/// signature's block. An entry that cannot serve both is refused, with the
/// reason.
pub async fn probe<'a>(rpc: &SolanaRpc<'a>, program: Address) -> Vec<Verdict<'a>> {
    let mut verdicts = Vec::new();
    for entry in rpc.endpoints().iter() {
        let served = oldest(rpc, entry, program).await;
        verdicts.push(Verdict { entry, served });
    }
    verdicts
}

fn reason(fail: Fail) -> String {
    match fail {
        Fail::Moves(cause, error) => format!("{cause}: {error}"),
        Fail::Stays(error) => error.to_string(),
    }
}

async fn oldest(
    rpc: &SolanaRpc<'_>,
    entry: &RpcEndpoint,
    program: Address,
) -> Result<Position, String> {
    let mut before = None;
    let mut last: Option<Position> = None;
    loop {
        let call = signatures_call(program, before, MAX_PAGE).map_err(|e| e.to_string())?;
        let result = rpc.on_entry(entry, &call).await.map_err(reason)?;
        let page =
            parse::signatures(&result, MAX_PAGE).map_err(|e| format!("malformed answer: {e}"))?;
        if let Some(listed) = page.listed.last() {
            last = Some(Position {
                slot: listed.slot,
                signature: listed.signature,
            });
        }
        match page.next {
            Some(next) => before = Some(next),
            None => break,
        }
    }
    let position = last.ok_or("the program has no signature")?;
    let detail = Detail::Signatures;
    let answer = match rpc
        .on_entry(entry, &block_call(position.slot, detail))
        .await
    {
        Ok(result) => Ok(result),
        Err(Fail::Stays(error)) => Err(error),
        Err(fail) => return Err(format!("block {}: {}", position.slot, reason(fail))),
    };
    match block_read(answer, position.slot, detail) {
        Ok(BlockRead::Block(block)) => match block.body {
            BlockBody::Signatures(signatures) if signatures.contains(&position.signature) => {
                Ok(position)
            }
            _ => Err(format!(
                "block {} does not hold signature {}",
                position.slot, position.signature
            )),
        },
        Ok(BlockRead::Skipped) => Err(format!("block {} read as skipped", position.slot)),
        Err(error) => Err(format!("block {}: {error}", position.slot)),
    }
}
