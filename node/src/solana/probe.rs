//! The history probe: whether each RPC entry serves a program's history
//! back to its first transaction. Each entry is asked alone, with no
//! failover, so one that cannot is named. An entry is judged against the
//! oldest signature any entry lists, so one whose history was pruned is
//! refused even though it serves the oldest it still holds; with one entry,
//! or every entry pruned alike, there is nothing to compare it with.

use super::rpc::{block_call, block_read, signatures_call, Fail, SolanaRpc, MAX_PAGE};
use super::{parse, BlockBody, BlockRead, Detail, Position, RpcError};
use crate::manifest::Address;
use crate::secrets::RpcEndpoint;

/// One entry's answer: the program's oldest signature and its slot, which
/// the entry listed and whose block it read; or why the entry is refused
/// for history.
#[derive(Debug)]
pub struct Verdict<'a> {
    pub entry: &'a RpcEndpoint,
    pub served: Result<Position, String>,
}

/// Asks every entry, in order, for `program`'s oldest signature, then each
/// entry for the block of the oldest any of them listed. An entry whose
/// listing ends later, or that cannot serve that block, is refused, with
/// the reason.
pub async fn probe<'a>(rpc: &SolanaRpc<'a>, program: Address) -> Vec<Verdict<'a>> {
    let mut listed = Vec::new();
    for entry in rpc.endpoints().iter() {
        listed.push((entry, oldest_listed(rpc, entry, program).await));
    }
    // The oldest of all, the first entry's on a tie.
    let oldest = listed
        .iter()
        .filter_map(|(_, found)| found.as_ref().ok())
        .fold(None, |held: Option<Position>, found| match held {
            Some(held) if held.slot <= found.slot => Some(held),
            _ => Some(*found),
        });
    let mut verdicts = Vec::new();
    for (entry, found) in listed {
        let served = match (found, oldest) {
            (Err(reason), _) => Err(reason),
            (Ok(own), Some(oldest)) if own.slot > oldest.slot => Err(format!(
                "its listing ends at slot {}, after slot {} another entry lists",
                own.slot, oldest.slot
            )),
            (Ok(_), Some(oldest)) => serves_block(rpc, entry, oldest).await,
            // An entry listed something, so `oldest` is set.
            (Ok(_), None) => Err("no oldest signature".to_owned()),
        };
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

/// The oldest signature `entry` lists for `program`, paging back until a
/// short page. A page that does not move back is refused, so a provider
/// that repeats itself cannot hold the probe.
async fn oldest_listed(
    rpc: &SolanaRpc<'_>,
    entry: &RpcEndpoint,
    program: Address,
) -> Result<Position, String> {
    let mut before: Option<Position> = None;
    let mut last: Option<Position> = None;
    loop {
        let call = signatures_call(program, before, MAX_PAGE).map_err(|e| e.to_string())?;
        let result = rpc.on_entry(entry, &call).await.map_err(reason)?;
        let page =
            parse::signatures(&result, MAX_PAGE).map_err(|e| RpcError::Malformed(e).to_string())?;
        if let Some(listed) = page.listed.last() {
            last = Some(Position {
                slot: listed.slot,
                signature: listed.signature,
            });
        }
        match (page.next, before) {
            (None, _) => break,
            (Some(next), Some(held)) if next == held || next.slot > held.slot => {
                return Err(format!(
                    "the listing did not move back past slot {}",
                    held.slot
                ));
            }
            (Some(next), _) => before = Some(next),
        }
    }
    last.ok_or_else(|| "the program has no signature".to_owned())
}

/// Whether `entry` serves the block of `oldest`, with that signature in it.
async fn serves_block(
    rpc: &SolanaRpc<'_>,
    entry: &RpcEndpoint,
    oldest: Position,
) -> Result<Position, String> {
    let detail = Detail::Signatures;
    let answer = match rpc.on_entry(entry, &block_call(oldest.slot, detail)).await {
        Ok(result) => Ok(result),
        Err(Fail::Stays(error)) => Err(error),
        Err(fail) => return Err(format!("block {}: {}", oldest.slot, reason(fail))),
    };
    match block_read(answer, oldest.slot, detail) {
        Ok(BlockRead::Block(block)) => match block.body {
            BlockBody::Signatures(signatures) if signatures.contains(&oldest.signature) => {
                Ok(oldest)
            }
            _ => Err(format!(
                "block {} does not hold signature {}",
                oldest.slot, oldest.signature
            )),
        },
        Ok(BlockRead::Skipped) => Err(format!("block {} read as skipped", oldest.slot)),
        Err(error) => Err(format!("block {}: {error}", oldest.slot)),
    }
}
