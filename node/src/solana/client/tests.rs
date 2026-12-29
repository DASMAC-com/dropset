//! The client task against an in-process Geyser server on a local port. The
//! server hands each stream to the test, which reads the requests off it
//! and writes the updates, so only a test whose subject is a wait waits on
//! a clock, on short injected ones.

use std::collections::BTreeSet;
use std::convert::Infallible;
use std::task::{Context, Poll};

use tokio::net::TcpListener;
use tokio::task::JoinHandle;
use tokio_stream::wrappers::{TcpListenerStream, UnboundedReceiverStream};
use tonic::codegen::{http, BoxFuture, Service};
use tonic::server::{Grpc, NamedService, StreamingService};
use tonic::{Request, Response};
use yellowstone_grpc_proto::geyser::{
    SubscribeUpdateAccount, SubscribeUpdateAccountInfo, SubscribeUpdatePing, SubscribeUpdateSlot,
};

use super::*;
use crate::manifest::Address;
use crate::records::drops::fake::Kept;
use crate::supervisor::task::fake;

/// The most any one wait of a test takes before it fails.
const LIMIT: Duration = Duration::from_secs(10);

/// Waits no test reaches unless it shortens one.
const SLOW: Timing = Timing {
    connect: LIMIT,
    stall: Duration::from_secs(600),
    settle: Duration::from_secs(600),
    ping: Duration::from_secs(600),
    check_every: Duration::from_secs(600),
    check_for: Duration::from_secs(600),
};

async fn soon<T>(what: impl Future<Output = T>) -> T {
    tokio::time::timeout(LIMIT, what)
        .await
        .expect("within the limit")
}

/// One stream a client opened, the test its server.
struct Conn {
    requests: Streaming<SubscribeRequest>,
    updates: mpsc::UnboundedSender<Result<SubscribeUpdate, Status>>,
}

impl Conn {
    /// The next request that is not a ping.
    async fn request(&mut self) -> SubscribeRequest {
        loop {
            let request = soon(self.requests.message()).await.unwrap().unwrap();
            if request.ping.is_none() {
                return request;
            }
        }
    }

    fn send(&self, filters: &[&str], kind: UpdateOneof) {
        let update = SubscribeUpdate {
            filters: filters.iter().map(|f| (*f).to_owned()).collect(),
            update_oneof: Some(kind),
            created_at: None,
        };
        let _ = self.updates.send(Ok(update));
    }

    fn status(&self, slot: u64, status: SlotStatus) {
        let slot = SubscribeUpdateSlot {
            slot,
            status: status.into(),
            ..SubscribeUpdateSlot::default()
        };
        self.send(&["slots"], UpdateOneof::Slot(slot));
    }

    /// A finalized slot, which every subscriber is told of.
    fn slot(&self, slot: u64) {
        self.status(slot, SlotStatus::SlotFinalized);
    }

    /// A write to `address` for the subscribers `request` names it under,
    /// as a provider stamps it.
    fn write(&self, request: &SubscribeRequest, address: Address) {
        let filters = names(request, address);
        self.send(&filters, account(address));
    }
}

fn account(address: Address) -> UpdateOneof {
    let Address::Solana(key) = address else {
        panic!("not a Solana address");
    };
    UpdateOneof::Account(SubscribeUpdateAccount {
        account: Some(SubscribeUpdateAccountInfo {
            pubkey: key.to_vec(),
            owner: vec![9; 32],
            ..SubscribeUpdateAccountInfo::default()
        }),
        ..SubscribeUpdateAccount::default()
    })
}

/// The filters of `request` that name `address`'s writes.
fn names(request: &SubscribeRequest, address: Address) -> Vec<&str> {
    let text = address.to_string();
    let holds = request
        .accounts
        .iter()
        .filter(|(_, f)| f.account.contains(&text));
    holds.map(|(name, _)| name.as_str()).collect()
}

/// The server's one method: refuses with `refuse`, or hands the stream to
/// the test.
#[derive(Clone)]
struct Fake {
    refuse: Option<Code>,
    conns: mpsc::UnboundedSender<Conn>,
}

impl StreamingService<SubscribeRequest> for Fake {
    type Response = SubscribeUpdate;
    type ResponseStream = UnboundedReceiverStream<Result<SubscribeUpdate, Status>>;
    type Future = BoxFuture<Response<Self::ResponseStream>, Status>;

    fn call(&mut self, request: Request<Streaming<SubscribeRequest>>) -> Self::Future {
        let this = self.clone();
        Box::pin(async move {
            assert_eq!(request.metadata().get("x-token").unwrap(), "TOKEN");
            if let Some(code) = this.refuse {
                // As a provider might, with the token in its text.
                return Err(Status::new(code, "bad token TOKEN"));
            }
            let (updates, sent) = mpsc::unbounded_channel();
            let requests = request.into_inner();
            let _ = this.conns.send(Conn { requests, updates });
            Ok(Response::new(UnboundedReceiverStream::new(sent)))
        })
    }
}

impl NamedService for Fake {
    const NAME: &'static str = "geyser.Geyser";
}

impl Service<http::Request<tonic::body::Body>> for Fake {
    type Response = http::Response<tonic::body::Body>;
    type Error = Infallible;
    type Future = BoxFuture<Self::Response, Infallible>;

    fn poll_ready(&mut self, _: &mut Context<'_>) -> Poll<Result<(), Infallible>> {
        Poll::Ready(Ok(()))
    }

    fn call(&mut self, request: http::Request<tonic::body::Body>) -> Self::Future {
        let this = self.clone();
        Box::pin(async move {
            let codec = tonic_prost::ProstCodec::<SubscribeUpdate, SubscribeRequest>::default();
            Ok(Grpc::new(codec).streaming(this, request).await)
        })
    }
}

/// Serves on a local port: the entry that names it, and its streams.
async fn serve(refuse: Option<Code>) -> (String, mpsc::UnboundedReceiver<Conn>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = listener.local_addr().unwrap().port();
    let (conns, opened) = mpsc::unbounded_channel();
    tokio::spawn(
        tonic::transport::Server::builder()
            .serve_with_incoming(Fake { refuse, conns }, TcpListenerStream::new(listener)),
    );
    (entry(port), opened)
}

fn entry(port: u16) -> String {
    format!("http://127.0.0.1:{port}/?x-token=TOKEN")
}

/// A client over `entries`, its task running, its lines and its stop.
struct Rig {
    client: SolanaClient,
    log: Kept,
    stop: Stop,
    task: JoinHandle<Result<(), AdapterError>>,
}

fn start(entries: &[&str], timing: Timing) -> Rig {
    let list = crate::secrets::parse_geyser("DROPSET_NODE_GEYSER_SOLANA", &entries.join(","));
    let log = Kept::default();
    let client = SolanaClient::new("solana", list.unwrap(), timing, Arc::new(log.clone()));
    let stop = Stop::default();
    let task = tokio::spawn({
        let (client, stop) = (client.clone(), stop.clone());
        async move { client.run(&stop).await }
    });
    Rig {
        client,
        log,
        stop,
        task,
    }
}

impl Rig {
    async fn open(&self, accounts: &[Address]) -> Subscription {
        soon(self.client.open(watching(accounts))).await.unwrap()
    }

    /// The chain lines written so far.
    fn lines(&self) -> Vec<ChainLine> {
        let chain = |line| match line {
            Line::Chain(line) => Some(line),
            _ => None,
        };
        self.log.lines().into_iter().filter_map(chain).collect()
    }

    /// The task's end, no line of its run having carried the token.
    async fn ended(self) -> Result<(), AdapterError> {
        let ended = soon(self.task).await.unwrap();
        let printed = format!("{:?} {ended:?}", self.log.lines());
        assert!(!printed.contains("TOKEN"), "{printed}");
        ended
    }
}

fn watching(accounts: &[Address]) -> Interest {
    Interest {
        accounts: accounts.to_vec(),
        mentions: Vec::new(),
    }
}

fn sol(byte: u8) -> Address {
    Address::Solana([byte; 32])
}

/// The address written, or the slot, of the next event.
#[derive(Debug, PartialEq)]
enum Seen {
    Write(Address),
    Slot(u64),
    Lost(LostCause),
}

async fn next(subscription: &mut Subscription) -> Seen {
    match soon(subscription.next()).await {
        ChainEvent::Write(write) => Seen::Write(write.address),
        ChainEvent::Slot(slot) => Seen::Slot(slot.slot),
        ChainEvent::Lost(cause) => Seen::Lost(cause),
        ChainEvent::Tx(tx) => panic!("a transaction: {tx:?}"),
    }
}

/// The next stream on `conns`, its first request read and its first slot
/// sent, which brings the client up.
async fn up(conns: &mut mpsc::UnboundedReceiver<Conn>) -> Conn {
    let mut conn = soon(conns.recv()).await.unwrap();
    let first = conn.request().await;
    assert!(first.accounts.is_empty(), "no interest is kept: {first:?}");
    conn.slot(1);
    conn
}

/// Reads requests until one asks for the writes of exactly `accounts`.
async fn asking(conn: &mut Conn, accounts: &[Address]) -> SubscribeRequest {
    let wanted: BTreeSet<String> = accounts.iter().map(Address::to_string).collect();
    loop {
        let request = conn.request().await;
        let filters = request.accounts.values();
        let asked: BTreeSet<String> = filters.flat_map(|f| f.account.clone()).collect();
        if asked == wanted {
            return request;
        }
    }
}

#[tokio::test]
async fn each_subscriber_gets_its_own_writes_and_every_slot_and_set_replaces_one() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    let mut conn = up(&mut conns).await;
    let mut a = rig.open(&[sol(1)]).await;
    let mut b = rig.open(&[sol(2)]).await;
    let request = asking(&mut conn, &[sol(1), sol(2)]).await;
    conn.write(&request, sol(1));
    conn.write(&request, sol(2));
    conn.slot(7);
    assert_eq!(next(&mut a).await, Seen::Write(sol(1)));
    assert_eq!(next(&mut a).await, Seen::Slot(7));
    assert_eq!(next(&mut b).await, Seen::Write(sol(2)));
    assert_eq!(next(&mut b).await, Seen::Slot(7));

    // `a` moves to another address on the same stream; `b` is untouched.
    a.set(watching(&[sol(3)]));
    let request = asking(&mut conn, &[sol(2), sol(3)]).await;
    assert!(names(&request, sol(1)).is_empty());
    conn.write(&request, sol(3));
    conn.write(&request, sol(2));
    assert_eq!(next(&mut a).await, Seen::Write(sol(3)));
    assert_eq!(next(&mut b).await, Seen::Write(sol(2)));

    // A dropped subscription leaves the request.
    drop(a);
    asking(&mut conn, &[sol(2)]).await;
    let last = rig.lines().pop().unwrap();
    let asked = Asked {
        subscribers: 1,
        accounts: 1,
        mentions: 0,
    };
    assert!(matches!(last, ChainLine::Changed { asked: a, .. } if a == asked));
}

#[tokio::test]
async fn a_full_queue_ends_its_own_subscription_alone() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    let mut conn = up(&mut conns).await;
    let mut slow = rig.open(&[sol(1)]).await;
    let mut quick = rig.open(&[sol(2)]).await;
    asking(&mut conn, &[sol(1), sol(2)]).await;
    // Slot events go to both; only `quick` reads.
    let over = u64::try_from(QUEUE).unwrap() + 1;
    for slot in 1..=over {
        conn.slot(slot);
        assert_eq!(next(&mut quick).await, Seen::Slot(slot));
    }
    // `slow` leaves the request; `quick` still gets its events.
    asking(&mut conn, &[sol(2)]).await;
    conn.slot(5_000);
    assert_eq!(next(&mut quick).await, Seen::Slot(5_000));
    // What was queued first, then the end, which stays the answer.
    for slot in 1..over {
        assert_eq!(next(&mut slow).await, Seen::Slot(slot));
    }
    assert_eq!(next(&mut slow).await, Seen::Lost(LostCause::Lagged));
    assert_eq!(next(&mut slow).await, Seen::Lost(LostCause::Lagged));
    let ended = |line: &ChainLine| matches!(line, ChainLine::Ended { subscriber, cause: "lagged", .. } if subscriber == "s1");
    assert_eq!(rig.lines().iter().filter(|line| ended(line)).count(), 1);
}

#[tokio::test]
async fn an_unreadable_update_ends_the_one_it_names_and_an_unnamed_one_is_logged_once() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    let mut conn = up(&mut conns).await;
    let mut a = rig.open(&[sol(1)]).await;
    let mut b = rig.open(&[sol(2)]).await;
    let request = asking(&mut conn, &[sol(1), sol(2)]).await;
    conn.send(&[], account(sol(1)));
    conn.send(&[], account(sol(1)));
    let empty = UpdateOneof::Account(SubscribeUpdateAccount::default());
    conn.send(&names(&request, sol(1)), empty);
    conn.slot(8);
    assert_eq!(next(&mut a).await, Seen::Lost(LostCause::Invalid));
    assert_eq!(next(&mut b).await, Seen::Slot(8));
    let lines = rig.lines();
    let unrouted = |line: &&ChainLine| matches!(line, ChainLine::Unrouted { .. });
    assert_eq!(lines.iter().filter(unrouted).count(), 1);
    let told = |line: &ChainLine| matches!(line, ChainLine::Ended { error: Some(_), .. });
    assert!(lines.iter().any(told), "{lines:?}");
}

#[tokio::test]
async fn a_stream_with_no_slot_stalls_and_moves_to_the_next_entry() {
    let ((one, mut first), (two, mut second)) = (serve(None).await, serve(None).await);
    let stall = Duration::from_millis(500);
    let rig = start(&[&one, &two], Timing { stall, ..SLOW });
    let mut conn = up(&mut first).await;
    let mut a = rig.open(&[sol(1)]).await;
    let request = asking(&mut conn, &[sol(1)]).await;
    // Slots past the interval keep it up.
    for slot in 2..22 {
        tokio::time::sleep(Duration::from_millis(50)).await;
        conn.slot(slot);
        assert_eq!(next(&mut a).await, Seen::Slot(slot));
    }
    // Writes past it do not: only a slot does.
    let writes = async {
        loop {
            conn.write(&request, sol(1));
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    };
    let lost = async {
        loop {
            match next(&mut a).await {
                Seen::Write(_) => {}
                seen => return seen,
            }
        }
    };
    let seen = tokio::select! {
        () = writes => unreachable!("writes have no end"),
        seen = soon(lost) => seen,
    };
    assert_eq!(seen, Seen::Lost(LostCause::Stalled));
    up(&mut second).await;
    let lines = rig.lines();
    let stalled = |line: &ChainLine| matches!(line, ChainLine::Stalled { stall_ms: 500, .. });
    assert!(lines.iter().any(stalled), "{lines:?}");
    let moved = |line: &ChainLine| matches!(line, ChainLine::Failover { detail, .. } if detail.contains("failed (timeout)"));
    assert!(lines.iter().any(moved), "{lines:?}");
}

#[tokio::test]
async fn a_dropped_connection_moves_to_the_second_entry_and_the_beat_counts_it() {
    let ((one, mut first), (two, mut second)) = (serve(None).await, serve(None).await);
    let rig = start(&[&one, &two], SLOW);
    let mut watch = ChainWatch::new(rig.client.clone());
    let conn = up(&mut first).await;
    let mut a = rig.open(&[sol(1), sol(2)]).await;
    let beat = |watch: &mut ChainWatch| match watch.beat(4) {
        Some(Line::Chain(ChainLine::Heartbeat(beat))) => beat,
        other => panic!("no beat: {other:?}"),
    };
    let before = beat(&mut watch);
    assert_eq!((before.reconnects, before.addresses), (0, 2));
    assert_eq!((before.newest_slot, before.up_secs), (Some(1), Some(0)));
    assert!(before.bytes_received > 0 && one.contains(&before.host));

    drop(conn);
    assert_eq!(next(&mut a).await, Seen::Lost(LostCause::Disconnected));
    let mut conn = up(&mut second).await;
    // The user opens again, on the new stream.
    let mut again = rig.open(&[sol(1)]).await;
    let request = asking(&mut conn, &[sol(1)]).await;
    conn.write(&request, sol(1));
    assert_eq!(next(&mut again).await, Seen::Write(sol(1)));
    let after = beat(&mut watch);
    assert_eq!((after.reconnects, after.addresses), (1, 1));
    assert!(two.contains(&after.host));
    assert_eq!(beat(&mut watch).reconnects, 0, "since the last beat");
}

#[tokio::test]
async fn every_entry_failing_on_auth_is_the_auth_error_and_one_other_is_not() {
    let (denied, _a) = serve(Some(Code::Unauthenticated)).await;
    let (barred, _b) = serve(Some(Code::PermissionDenied)).await;
    let ended = start(&[&denied, &barred], SLOW).ended().await;
    assert!(matches!(ended, Err(AdapterError::Auth(_))), "{ended:?}");

    let (down, _c) = serve(Some(Code::Unavailable)).await;
    let ended = start(&[&denied, &down], SLOW).ended().await;
    assert!(matches!(ended, Err(AdapterError::Failed(_))), "{ended:?}");
}

#[tokio::test]
async fn an_entry_that_gives_no_slot_fails_its_place_in_the_round() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    drop(soon(conns.recv()).await.unwrap());
    // One try, then the supervisor's backoff: never a reconnect at once.
    let ended = rig.ended().await;
    assert!(matches!(ended, Err(AdapterError::Failed(_))), "{ended:?}");
}

#[tokio::test]
async fn a_refused_request_is_a_setting_error_logged_with_its_counts() {
    let ((one, mut conns), (two, mut second)) = (serve(None).await, serve(None).await);
    let rig = start(&[&one, &two], SLOW);
    let mut conn = up(&mut conns).await;
    let mut a = rig.open(&[sol(1), sol(2)]).await;
    asking(&mut conn, &[sol(1), sol(2)]).await;
    let refusal = Status::invalid_argument("too many accounts for TOKEN");
    conn.updates.send(Err(refusal)).unwrap();
    assert_eq!(next(&mut a).await, Seen::Lost(LostCause::Disconnected));
    let log = rig.log.clone();
    let ended = rig.ended().await;
    assert!(matches!(ended, Err(AdapterError::Config(_))), "{ended:?}");
    assert!(second.try_recv().is_err(), "no other entry is asked");
    let asked = Asked {
        subscribers: 1,
        accounts: 2,
        mentions: 0,
    };
    let refused = |line: &Line| matches!(line, Line::Chain(ChainLine::Refused { asked: a, .. }) if *a == asked);
    assert!(log.lines().iter().any(refused));
}

#[tokio::test]
async fn a_stop_ends_every_subscription_within_the_stages_deadline() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    let _conn = up(&mut conns).await;
    let (mut a, mut b) = (rig.open(&[sol(1)]).await, rig.open(&[]).await);
    fake::set(&rig.stop);
    let within = crate::runtime::STAGE_TWO;
    let ended = tokio::time::timeout(within, rig.task).await;
    assert_eq!(ended.unwrap().unwrap(), Ok(()));
    assert_eq!(next(&mut a).await, Seen::Lost(LostCause::Shutdown));
    assert_eq!(next(&mut b).await, Seen::Lost(LostCause::Shutdown));
    let refused = soon(rig.client.open(Interest::default())).await;
    assert_eq!(refused.err(), Some(LostCause::Shutdown));
    let mut watch = ChainWatch::new(rig.client);
    assert!(watch.beat(9).is_none(), "a stopped chain has no line");
}

#[tokio::test]
async fn an_open_waits_for_the_stream_or_the_stop_and_an_abort_ends_what_is_open() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    let conn = soon(conns.recv()).await.unwrap();
    let mut waiting = Box::pin(rig.client.open(Interest::default()));
    let early = tokio::time::timeout(Duration::from_millis(20), &mut waiting).await;
    assert!(early.is_err(), "no slot yet");
    conn.slot(1);
    let mut opened = soon(waiting).await.unwrap();
    rig.task.abort();
    assert_eq!(next(&mut opened).await, Seen::Lost(LostCause::Disconnected));

    // With no run there, as in the backoff, a stop still ends a waiting
    // one and the heartbeat's line.
    let mut watch = ChainWatch::new(rig.client.clone());
    assert!(watch.beat(1).is_some());
    let mut waiting = Box::pin(rig.client.open(Interest::default()));
    let early = tokio::time::timeout(Duration::from_millis(20), &mut waiting).await;
    assert!(early.is_err(), "the stream is down");
    fake::set(&rig.stop);
    assert_eq!(soon(waiting).await.err(), Some(LostCause::Shutdown));
    assert!(watch.beat(2).is_none());
}

#[tokio::test]
async fn the_client_pings_and_answers_a_ping_with_no_filter_touched() {
    let (one, mut conns) = serve(None).await;
    let ping = Duration::from_millis(50);
    let _rig = start(&[&one], Timing { ping, ..SLOW });
    let mut conn = up(&mut conns).await;
    let own = soon(conn.requests.message()).await.unwrap().unwrap();
    assert!(own.ping.is_some() && own.slots.is_empty(), "{own:?}");

    let (one, mut conns) = serve(None).await;
    let _rig = start(&[&one], SLOW);
    let mut conn = up(&mut conns).await;
    conn.send(&[], UpdateOneof::Ping(SubscribeUpdatePing {}));
    let answer = soon(conn.requests.message()).await.unwrap().unwrap();
    assert!(answer.ping.is_some(), "{answer:?}");
}

#[tokio::test]
async fn the_backup_is_checked_beside_the_live_stream() {
    let ((one, mut first), (two, mut second)) = (serve(None).await, serve(None).await);
    let timing = Timing {
        check_every: Duration::from_millis(50),
        check_for: Duration::from_millis(400),
        ..SLOW
    };
    let rig = start(&[&one, &two], timing);
    let live = up(&mut first).await;
    let mut backup = soon(second.recv()).await.unwrap();
    let request = backup.request().await;
    assert!(request.blocks_meta.is_empty() && request.accounts.is_empty());
    for slot in 10..13 {
        live.status(slot, SlotStatus::SlotFirstShredReceived);
        backup.status(slot, SlotStatus::SlotFirstShredReceived);
    }
    // Under way before the check: not timed.
    live.slot(9);
    backup.slot(9);
    let checked = |line: ChainLine| match line {
        ChainLine::BackupChecked {
            slots,
            host,
            backup,
            ..
        } => Some((slots, host, backup)),
        _ => None,
    };
    let (slots, host, named) = soon(async {
        loop {
            if let Some(found) = rig.lines().into_iter().find_map(checked) {
                return found;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await;
    assert_eq!(slots, 3);
    assert!(one.contains(&host) && two.contains(&named));

    // The next check finds the backup dead: a line, and the stream goes on.
    drop(backup);
    let mut next_check = soon(second.recv()).await.unwrap();
    next_check.request().await;
    drop(next_check);
    let failed = |line: &ChainLine| matches!(line, ChainLine::BackupCheckFailed { .. });
    soon(async {
        while !rig.lines().iter().any(failed) {
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await;
    let mut a = rig.open(&[]).await;
    live.slot(20);
    assert_eq!(next(&mut a).await, Seen::Slot(20));
}

#[tokio::test]
async fn the_backups_gaps_are_signed_and_ranked() {
    let start = Instant::now();
    let at = |micros: u64| start + Duration::from_micros(micros);
    // The backup is 1 to 100 µs later, but for slot 1, 50 µs sooner.
    let live: Arrivals = (1..=100).map(|slot| (slot, at(1_000))).collect();
    let mut backup: Arrivals = (1..=100).map(|slot| (slot, at(1_000 + slot))).collect();
    backup.insert(1, at(950));
    backup.insert(500, at(1));
    assert_eq!(compare(&live, &backup), (100, Some((50, 99))));
    let only: Arrivals = [(1, at(950))].into();
    assert_eq!(compare(&live, &only), (1, Some((-50, -50))));
    assert_eq!(compare(&live, &Arrivals::new()), (0, None));
}

#[tokio::test]
async fn a_stream_that_drops_at_once_reaches_the_backoff_and_a_settled_one_does_not() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    drop(up(&mut conns).await);
    let ended = rig.ended().await;
    assert!(matches!(ended, Err(AdapterError::Failed(_))), "{ended:?}");

    let settle = Duration::ZERO;
    let _rig = start(&[&one], Timing { settle, ..SLOW });
    drop(up(&mut conns).await);
    up(&mut conns).await;
}

#[tokio::test]
async fn an_entry_that_never_answers_times_out() {
    // It takes the connection and says nothing, as a stuck handshake does.
    let silent = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = entry(silent.local_addr().unwrap().port());
    let connect = Duration::from_millis(100);
    let rig = start(&[&url], Timing { connect, ..SLOW });
    let log = rig.log.clone();
    let ended = rig.ended().await;
    assert!(matches!(ended, Err(AdapterError::Failed(_))), "{ended:?}");
    let timed_out = |line: &Line| matches!(line, Line::Chain(ChainLine::Failover { detail, .. }) if detail.contains("(timeout)"));
    assert!(log.lines().iter().any(timed_out));
}

#[tokio::test]
async fn a_large_write_arrives_once_however_often_it_names_its_subscriber() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    let mut conn = up(&mut conns).await;
    let mut a = rig.open(&[sol(1)]).await;
    let request = asking(&mut conn, &[sol(1)]).await;
    let mut large = account(sol(1));
    if let UpdateOneof::Account(write) = &mut large {
        // The largest account there is, over the transport's default limit.
        write.account.as_mut().unwrap().data = vec![7; 10 << 20];
    }
    let name = names(&request, sol(1))[0];
    conn.send(&[name, name, name], large);
    conn.slot(2);
    let ChainEvent::Write(write) = soon(a.next()).await else {
        panic!("not a write");
    };
    assert_eq!(write.account.data.len(), 10 << 20);
    assert_eq!(next(&mut a).await, Seen::Slot(2));
}

#[tokio::test]
async fn the_heartbeat_writes_the_chains_line_after_its_own() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    let _conn = up(&mut conns).await;
    let _open = rig.open(&[]).await;
    let watch = ChainWatch::new(rig.client.clone());
    let mut heart = crate::supervisor::heartbeat::Heartbeat::new(LIMIT, Instant::now())
        .with_chains(vec![watch]);
    let beat = crate::logger::Beat::default();
    let lines = heart.load_lines(&beat, &crate::writer::WriterFigures::default());
    assert!(
        matches!(lines.as_slice(), [Line::Chain(ChainLine::Heartbeat(_))]),
        "{lines:?}"
    );
}

#[tokio::test]
async fn a_token_that_gave_a_slot_is_not_called_refused() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    let conn = up(&mut conns).await;
    let refusal = Status::unauthenticated("bad token TOKEN");
    conn.updates.send(Err(refusal)).unwrap();
    let ended = rig.ended().await;
    assert!(matches!(ended, Err(AdapterError::Failed(_))), "{ended:?}");
}

#[tokio::test]
async fn only_a_full_request_queue_is_the_providers_fault() {
    let (requests, queued) = mpsc::channel(1);
    let ping = SubscribeRequest::default;
    assert!(matches!(ask(&requests, ping()), Ok(true)));
    assert!(matches!(ask(&requests, ping()), Err(fault) if fault.cause == FailoverCause::Timeout));
    drop(queued);
    assert!(matches!(ask(&requests, ping()), Ok(false)));
}

#[tokio::test]
async fn an_interest_set_to_what_it_was_sends_nothing() {
    let (one, mut conns) = serve(None).await;
    let rig = start(&[&one], SLOW);
    let mut conn = up(&mut conns).await;
    let mut a = rig.open(&[sol(1)]).await;
    asking(&mut conn, &[sol(1)]).await;
    a.set(watching(&[sol(1)]));
    // The change is taken before the update that follows it.
    conn.slot(2);
    assert_eq!(next(&mut a).await, Seen::Slot(2));
    let changed = |line: &&ChainLine| matches!(line, ChainLine::Changed { .. });
    assert_eq!(rig.lines().iter().filter(changed).count(), 1);
}
