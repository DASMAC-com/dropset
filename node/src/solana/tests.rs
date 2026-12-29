#![allow(
    clippy::arithmetic_side_effects,
    reason = "a test's arithmetic is on its own small fixtures"
)]

use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use serde_json::{json, Value};

use super::limit::{Class, Limit};
use super::*;
use crate::secrets::{parse_rpc, RpcEndpoints};

/// What a server answers one request with: the HTTP status and the body.
type Answer = Box<dyn Fn(&str, &Value) -> (u16, Value) + Send + Sync>;

/// A JSON-RPC server on a local port, answering each request through its
/// `Answer` on a thread of its own, one connection per request.
struct Server {
    port: u16,
    hits: Arc<AtomicUsize>,
}

fn serve(answer: Answer) -> Server {
    let listener = TcpListener::bind("127.0.0.1:0").expect("a local port");
    let port = listener.local_addr().expect("bound").port();
    let hits = Arc::new(AtomicUsize::new(0));
    let counted = Arc::clone(&hits);
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { return };
            let mut reader = BufReader::new(stream.try_clone().expect("a clone"));
            let mut length = 0;
            loop {
                let mut line = String::new();
                if reader.read_line(&mut line).unwrap_or(0) == 0 || line == "\r\n" {
                    break;
                }
                let lower = line.to_ascii_lowercase();
                if let Some(value) = lower.strip_prefix("content-length:") {
                    length = value.trim().parse().expect("a length");
                }
            }
            let mut body = vec![0; length];
            reader.read_exact(&mut body).expect("the body");
            counted.fetch_add(1, Ordering::SeqCst);
            let request: Value = serde_json::from_slice(&body).expect("JSON");
            let method = request["method"].as_str().expect("a method");
            let (status, reply) = answer(method, &request["params"]);
            let reply = reply.to_string();
            // `Retry-After: 0`, so a waited-out rate limit costs no time.
            let head = format!(
                "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n\
                 Content-Length: {}\r\nRetry-After: 0\r\nConnection: close\r\n\r\n",
                reply.len()
            );
            let _ = stream.write_all(head.as_bytes());
            let _ = stream.write_all(reply.as_bytes());
        }
    });
    Server { port, hits }
}

/// A JSON-RPC result.
fn ok(result: Value) -> (u16, Value) {
    (200, json!({"jsonrpc": "2.0", "id": 1, "result": result}))
}

/// A JSON-RPC error, sent with status 200 as a provider sends it.
fn rpc_error(code: i64) -> (u16, Value) {
    let error = json!({"code": code, "message": "not here"});
    (200, json!({"jsonrpc": "2.0", "id": 1, "error": error}))
}

/// The RPC list over `servers`, in order.
fn list(servers: &[&Server]) -> RpcEndpoints {
    let entries: Vec<String> = servers
        .iter()
        .map(|s| format!("http://127.0.0.1:{0}/KEY|ws://127.0.0.1:{0}/KEY", s.port))
        .collect();
    parse_rpc("DROPSET_NODE_RPC_SOLANA", &entries.join(",")).expect("valid")
}

/// A client over `endpoints` and the cursor lines it logged.
fn client(endpoints: &RpcEndpoints) -> (SolanaRpc<'_>, Arc<Mutex<Vec<String>>>) {
    let lines = Arc::new(Mutex::new(Vec::new()));
    let logged = Arc::clone(&lines);
    let log = Box::new(move |line: &str| logged.lock().unwrap().push(line.to_owned()));
    let rpc = SolanaRpc::new("solana", endpoints, 1_000, log).expect("a client");
    (rpc, lines)
}

fn sig(n: u8) -> Signature {
    Signature([n; 64])
}

fn addr(n: u8) -> Address {
    Address::Solana([n; 32])
}

fn block_of(signatures: &[Signature]) -> Value {
    let signatures: Vec<String> = signatures.iter().map(ToString::to_string).collect();
    json!({"parentSlot": 4, "blockTime": 1_700_000_000, "signatures": signatures})
}

#[tokio::test]
async fn an_account_read_returns_present_and_absent_accounts_at_one_slot() {
    let server = serve(Box::new(|method, params| {
        assert_eq!(method, "getMultipleAccounts");
        assert_eq!(params[1]["commitment"], "processed");
        let owner = addr(9).to_string();
        let data = STANDARD.encode([1, 2, 3]);
        let present = json!({"owner": owner, "lamports": 5, "data": [data, "base64"]});
        ok(json!({"context": {"slot": 77}, "value": [present, null]}))
    }));
    let endpoints = list(&[&server]);
    let (rpc, _) = client(&endpoints);
    let read = rpc.read_accounts(&[addr(1), addr(2)]).await.expect("read");
    let account = Account {
        owner: addr(9),
        lamports: 5,
        data: vec![1, 2, 3],
    };
    assert_eq!(
        read,
        AccountsRead {
            slot: 77,
            accounts: vec![(addr(1), Some(account)), (addr(2), None)],
        }
    );
}

/// The capture's read waits out a provider that has not reached the slot.
#[tokio::test]
async fn a_read_since_a_slot_waits_for_a_provider_that_is_behind() {
    let asked = AtomicUsize::new(0);
    let server = serve(Box::new(move |_, params| {
        assert_eq!(params[1]["minContextSlot"], 80);
        assert_eq!(params[1]["commitment"], "confirmed");
        match asked.fetch_add(1, Ordering::SeqCst) {
            0 => rpc_error(-32016),
            _ => ok(json!({"context": {"slot": 81}, "value": [null]})),
        }
    }));
    let endpoints = list(&[&server]);
    let (rpc, _) = client(&endpoints);
    let read = rpc.read_since(&[addr(1)], 80).await.expect("read");
    assert_eq!((read.slot, read.accounts), (81, vec![(addr(1), None)]));
}

#[tokio::test]
async fn a_simulation_gives_the_accounts_and_balances_or_the_programs_error() {
    let filled = json!({
        "err": null,
        "logs": ["Program data: AQI="],
        "accounts": [null],
        "preTokenBalances": [],
        "postTokenBalances": [{
            "accountIndex": 3,
            "mint": addr(4).to_string(),
            "uiTokenAmount": {"amount": "12"},
        }],
    });
    let refused = json!({"err": {"InstructionError": [1, {"Custom": 6038}]}, "logs": null});
    let old = json!({"err": null, "logs": [], "accounts": [null]});
    let answers = Mutex::new(vec![old, refused, filled]);
    let server = serve(Box::new(move |method, params| {
        assert_eq!(method, "simulateTransaction");
        assert_eq!(params[0], "BwgJ");
        assert_eq!(params[1]["sigVerify"], false);
        let value = answers.lock().unwrap().pop().expect("three calls");
        ok(json!({"context": {"slot": 9}, "value": value}))
    }));
    let endpoints = list(&[&server]);
    let (rpc, _) = client(&endpoints);

    let done = rpc.simulate(&[7, 8, 9], &[addr(1)], 5).await.expect("ran");
    assert_eq!((done.slot, &done.refusal), (9, &None));
    assert_eq!(done.logs, ["Program data: AQI="]);
    assert_eq!(done.accounts, [(addr(1), None)]);
    let balance = TokenBalance {
        account: 3,
        mint: addr(4),
        owner: None,
        amount: 12,
    };
    assert_eq!((done.pre_tokens, done.post_tokens), (vec![], vec![balance]));

    let done = rpc.simulate(&[7, 8, 9], &[addr(1)], 5).await.expect("ran");
    assert_eq!(done.refusal.expect("refused").custom, Some((1, 6038)));

    // Older node software gives no balances, and so no amounts.
    let done = rpc.simulate(&[7, 8, 9], &[addr(1)], 5).await;
    assert!(matches!(done, Err(RpcError::Malformed(_))), "{done:?}");
}

#[tokio::test]
async fn more_than_100_addresses_are_refused_unsent() {
    let server = serve(Box::new(|_, _| panic!("nothing is sent")));
    let endpoints = list(&[&server]);
    let (rpc, _) = client(&endpoints);
    let addresses = vec![addr(1); 101];
    let read = rpc.read_accounts(&addresses).await;
    assert_eq!(read, Err(RpcError::Caller("more than 100 addresses")));
    assert_eq!(server.hits.load(Ordering::SeqCst), 0);
}

#[tokio::test]
async fn signatures_page_back_by_position() {
    let server = serve(Box::new(|method, params| {
        assert_eq!(method, "getSignaturesForAddress");
        assert_eq!(params[1]["commitment"], "finalized");
        let entry =
            |n: u8, slot: u64| json!({"signature": sig(n).to_string(), "slot": slot, "err": null});
        match params[1].get("before").and_then(Value::as_str) {
            None => ok(json!([entry(3, 30), entry(2, 20)])),
            Some(before) => {
                assert_eq!(before, sig(2).to_string());
                ok(json!([entry(1, 10)]))
            }
        }
    }));
    let endpoints = list(&[&server]);
    let (rpc, _) = client(&endpoints);
    let first = rpc.signatures(addr(1), None, 2).await.expect("page 1");
    let next = first.next.expect("a full page continues");
    assert_eq!(
        next,
        Position {
            slot: 20,
            signature: sig(2)
        }
    );
    let second = rpc
        .signatures(addr(1), Some(next), 2)
        .await
        .expect("page 2");
    let slots: Vec<u64> = first
        .listed
        .iter()
        .chain(&second.listed)
        .map(|l| l.slot)
        .collect();
    assert_eq!(slots, [30, 20, 10]);
    assert_eq!(second.next, None, "a short page holds the oldest");
}

#[tokio::test]
async fn a_skipped_slot_is_an_absence() {
    let server = serve(Box::new(|_, _| rpc_error(-32007)));
    let endpoints = list(&[&server]);
    let (rpc, lines) = client(&endpoints);
    let read = rpc.block(5, Detail::Signatures).await;
    assert_eq!(read, Ok(BlockRead::Skipped));
    assert!(lines.lock().unwrap().is_empty(), "the cursor stayed");
}

#[tokio::test]
async fn a_block_not_available_moves_to_the_next_entry() {
    let first = serve(Box::new(|_, _| rpc_error(-32004)));
    let second = serve(Box::new(|_, _| ok(block_of(&[sig(1)]))));
    let endpoints = list(&[&first, &second]);
    let (rpc, lines) = client(&endpoints);
    let read = rpc.block(5, Detail::Signatures).await.expect("read");
    let BlockRead::Block(block) = read else {
        panic!("{read:?}")
    };
    assert_eq!(block.body, BlockBody::Signatures(vec![sig(1)]));
    let lines = lines.lock().unwrap();
    assert_eq!(lines.len(), 1, "{lines:?}");
    assert!(
        lines[0].contains("HTTP failed (not served)"),
        "{}",
        lines[0]
    );
    assert!(!lines[0].contains("KEY"), "{}", lines[0]);
}

#[tokio::test]
async fn a_rate_limit_answer_to_a_backfill_is_waited_out_on_the_same_entry() {
    let calls = Arc::new(AtomicUsize::new(0));
    let counted = Arc::clone(&calls);
    let first = serve(Box::new(move |_, _| {
        if counted.fetch_add(1, Ordering::SeqCst) < 2 {
            (429, json!({}))
        } else {
            ok(json!([]))
        }
    }));
    let second = serve(Box::new(|_, _| panic!("no failover")));
    let endpoints = list(&[&first, &second]);
    let (rpc, lines) = client(&endpoints);
    let page = rpc.signatures(addr(1), None, 10).await.expect("a page");
    assert!(page.listed.is_empty());
    assert_eq!(first.hits.load(Ordering::SeqCst), 3);
    assert_eq!(second.hits.load(Ordering::SeqCst), 0);
    assert!(lines.lock().unwrap().is_empty());
}

#[tokio::test(start_paused = true)]
async fn live_calls_are_served_ahead_of_backfill_under_a_small_limit() {
    let limit = Arc::new(Limit::new(2));
    let start = tokio::time::Instant::now();
    // The first window is spent, so every request below waits.
    limit.take(Class::Live).await;
    limit.take(Class::Live).await;
    let served = Arc::new(Mutex::new(Vec::new()));
    let mut tasks = Vec::new();
    for class in [Class::Backfill; 3].into_iter().chain([Class::Live; 3]) {
        let (limit, served) = (Arc::clone(&limit), Arc::clone(&served));
        tasks.push(tokio::spawn(async move {
            limit.take(class).await;
            let second = start.elapsed().as_secs();
            served.lock().unwrap().push((class, second));
        }));
    }
    for task in tasks {
        task.await.expect("joined");
    }
    let served = served.lock().unwrap();
    let classes: Vec<Class> = served.iter().map(|(class, _)| *class).collect();
    assert_eq!(
        classes,
        [
            Class::Live,
            Class::Live,
            Class::Live,
            Class::Backfill,
            Class::Backfill,
            Class::Backfill
        ]
    );
    // At most two a second, and at most one of them a backfill.
    for second in 1..=5 {
        let at: Vec<&Class> = served
            .iter()
            .filter(|(_, s)| *s == second)
            .map(|(class, _)| class)
            .collect();
        assert!(at.len() <= 2, "{served:?}");
        let backfills = at.iter().filter(|c| ***c == Class::Backfill).count();
        assert!(backfills <= 1, "{served:?}");
    }
}

/// A listing entry for signature `n` at `slot`, as a page carries it.
fn listed(n: u8, slot: u64) -> Value {
    json!({"signature": sig(n).to_string(), "slot": slot, "err": null})
}

#[tokio::test]
async fn the_probe_refuses_a_pruned_entry_that_serves_its_own_oldest() {
    // The pruned entry lists only signature 8 at slot 9, and serves that
    // block; the full entry lists back to signature 7 at slot 5.
    let full = serve(Box::new(|method, params| match method {
        "getSignaturesForAddress" => ok(json!([listed(8, 9), listed(7, 5)])),
        "getBlock" => {
            assert_eq!(params[0], 5, "the oldest any entry listed");
            ok(block_of(&[sig(7)]))
        }
        other => panic!("{other}"),
    }));
    let pruned = serve(Box::new(|method, _| match method {
        "getSignaturesForAddress" => ok(json!([listed(8, 9)])),
        "getBlock" => ok(block_of(&[sig(8)])),
        other => panic!("{other}"),
    }));
    let endpoints = list(&[&full, &pruned]);
    let (rpc, _) = client(&endpoints);
    let verdicts = probe(&rpc, addr(1)).await;
    assert_eq!(
        verdicts[0].served,
        Ok(Position {
            slot: 5,
            signature: sig(7)
        })
    );
    let refused = verdicts[1].served.as_ref().expect_err("refused");
    assert!(
        refused.contains("ends at slot 9, after slot 5"),
        "{refused}"
    );
    assert_eq!(pruned.hits.load(Ordering::SeqCst), 1, "no block read");
}

#[tokio::test]
async fn the_probe_pages_back_and_refuses_a_listing_that_stands_still() {
    let full_page = |top: u64| -> Value {
        let page: Vec<Value> = (0..1_000u64)
            .map(|i| listed(u8::try_from(i % 200).unwrap(), top - i))
            .collect();
        json!(page)
    };
    let paging = serve(Box::new(move |method, params| match method {
        "getSignaturesForAddress" => match params[1].get("before") {
            None => ok(full_page(2_000)),
            Some(_) => ok(json!([listed(250, 1)])),
        },
        "getBlock" => ok(block_of(&[sig(250)])),
        other => panic!("{other}"),
    }));
    let stuck = serve(Box::new(move |method, _| match method {
        "getSignaturesForAddress" => ok(full_page(2_000)),
        other => panic!("{other}"),
    }));
    let endpoints = list(&[&paging, &stuck]);
    let (rpc, _) = client(&endpoints);
    let verdicts = probe(&rpc, addr(1)).await;
    assert_eq!(
        verdicts[0].served,
        Ok(Position {
            slot: 1,
            signature: sig(250)
        })
    );
    let refused = verdicts[1].served.as_ref().expect_err("refused");
    assert!(refused.contains("did not move back"), "{refused}");
    assert_eq!(stuck.hits.load(Ordering::SeqCst), 2);
}

#[tokio::test]
async fn a_round_that_fails_everywhere_ends_and_the_next_read_starts_at_entry_1() {
    let calls = Arc::new(AtomicUsize::new(0));
    let counted = Arc::clone(&calls);
    let first = serve(Box::new(move |_, _| {
        if counted.fetch_add(1, Ordering::SeqCst) == 0 {
            (500, json!({}))
        } else {
            ok(json!([]))
        }
    }));
    let second = serve(Box::new(|_, _| (500, json!({}))));
    let endpoints = list(&[&first, &second]);
    let (rpc, lines) = client(&endpoints);
    let read = rpc.signatures(addr(1), None, 10).await;
    assert_eq!(read, Err(RpcError::AllFailed));
    assert_eq!(lines.lock().unwrap().len(), 2, "one line per move");
    let page = rpc
        .signatures(addr(1), None, 10)
        .await
        .expect("entry 1 again");
    assert!(page.listed.is_empty());
    assert_eq!(first.hits.load(Ordering::SeqCst), 2);
    assert_eq!(second.hits.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn a_rate_limit_answer_to_a_live_read_fails_over() {
    let first = serve(Box::new(|_, _| (429, json!({}))));
    let second = serve(Box::new(|_, _| {
        ok(json!({"context": {"slot": 3}, "value": [null]}))
    }));
    let endpoints = list(&[&first, &second]);
    let (rpc, lines) = client(&endpoints);
    let read = rpc.read_accounts(&[addr(1)]).await.expect("read");
    assert_eq!(read.slot, 3);
    assert_eq!(
        first.hits.load(Ordering::SeqCst),
        1,
        "no wait on a live read"
    );
    assert!(lines.lock().unwrap()[0].contains("(rate limit)"));
}

#[test]
fn a_providers_text_is_escaped_and_cut() {
    assert_eq!(super::tame("line\nforged"), "line\\nforged");
    let long = "x".repeat(300);
    assert_eq!(super::tame(&long).chars().count(), 201);
}

#[tokio::test]
async fn the_probe_refuses_an_entry_with_short_history() {
    let history = |cleaned: bool| -> Answer {
        Box::new(move |method: &str, _: &Value| match method {
            "getSignaturesForAddress" => ok(json!([
                {"signature": sig(7).to_string(), "slot": 5, "err": null}
            ])),
            "getBlock" if cleaned => rpc_error(-32001),
            "getBlock" => ok(block_of(&[sig(6), sig(7)])),
            other => panic!("{other}"),
        })
    };
    let full = serve(history(false));
    let short = serve(history(true));
    let endpoints = list(&[&full, &short]);
    let (rpc, _) = client(&endpoints);
    let verdicts = probe(&rpc, addr(1)).await;
    assert_eq!(verdicts.len(), 2);
    assert_eq!(
        verdicts[0].served,
        Ok(Position {
            slot: 5,
            signature: sig(7)
        })
    );
    let refused = verdicts[1].served.as_ref().expect_err("refused");
    assert!(refused.contains("block 5: not served"), "{refused}");
}

/// One transaction at the `json` encoding, signed `sig(3)`, as
/// `getTransaction` answers it and as each of a full block's entries.
fn tx_json() -> Value {
    let keys = [addr(1), addr(2)].map(|a| a.to_string());
    let data = bs58::encode([9, 8]).into_string();
    json!({
            "slot": 42,
            "transaction": {
                "signatures": [sig(3).to_string()],
                "message": {
                    "accountKeys": keys,
                    "instructions": [{"programIdIndex": 1, "accounts": [0, 2], "data": data}],
                },
            },
            "meta": {
                "err": {"InstructionError": [0, "Custom"]},
                "fee": 5000,
                "logMessages": ["Program log: hi"],
                "innerInstructions": [{"index": 0, "instructions": []}],
                "preBalances": [10, 20, 30],
                "postBalances": [5, 20, 30],
                "preTokenBalances": [],
                "postTokenBalances": [{
                    "accountIndex": 2,
                    "mint": addr(4).to_string(),
                    "owner": addr(1).to_string(),
                    "uiTokenAmount": {"amount": "123"},
                }],
                "loadedAddresses": {"writable": [addr(5).to_string()], "readonly": []},
            },
    })
}

#[tokio::test]
async fn a_full_block_places_each_transaction() {
    let server = serve(Box::new(|method, params| {
        assert_eq!(
            (method, &params[1]["transactionDetails"]),
            ("getBlock", &json!("full"))
        );
        ok(json!({"parentSlot": 6, "blockTime": null, "transactions": [tx_json(), tx_json()]}))
    }));
    let endpoints = list(&[&server]);
    let (rpc, _) = client(&endpoints);
    let read = rpc.block(7, Detail::Full).await.expect("read");
    let BlockRead::Block(block) = read else {
        panic!("{read:?}")
    };
    assert_eq!((block.slot, block.parent, block.time), (7, 6, None));
    let BlockBody::Full(txs) = block.body else {
        panic!("{:?}", block.body)
    };
    let placed: Vec<(u64, Option<u32>)> = txs.iter().map(|tx| (tx.slot, tx.index)).collect();
    assert_eq!(
        placed,
        [(7, Some(0)), (7, Some(1))],
        "the block's slot, not the tx's"
    );
}

#[tokio::test]
async fn a_transaction_reads_into_the_stream_shape() {
    let server = serve(Box::new(|method, _| {
        assert_eq!(method, "getTransaction");
        ok(tx_json())
    }));
    let endpoints = list(&[&server]);
    let (rpc, _) = client(&endpoints);
    let tx = rpc.transaction(sig(3)).await.expect("a transaction");
    assert_eq!(
        (tx.slot, tx.index, tx.signature, tx.failed),
        (42, None, sig(3), true)
    );
    assert_eq!(tx.message.accounts, [addr(1), addr(2), addr(5)]);
    assert_eq!(
        tx.message.instructions,
        [Instruction {
            program: 1,
            accounts: vec![0, 2],
            data: vec![9, 8]
        }]
    );
    assert_eq!(tx.meta.logs, ["Program log: hi"]);
    assert_eq!(tx.meta.pre_balances, [10, 20, 30]);
    assert_eq!(tx.meta.post_tokens[0].amount, 123);
    assert_eq!(tx.meta.inner.len(), 1);
}

#[test]
fn a_signature_parses_back_from_its_text() {
    assert_eq!(Signature::parse(&sig(5).to_string()), Some(sig(5)));
    assert_eq!(Signature::parse(&addr(5).to_string()), None, "32 bytes");
    assert_eq!(Signature::parse("0OIl"), None, "not base58");
}
