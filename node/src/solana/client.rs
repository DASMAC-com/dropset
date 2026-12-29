//! The live half of the Solana chain client: the one supervised task that
//! holds a chain's one Geyser stream, and the handle its users subscribe
//! through (`docs/node/solana.md`, "The client task").
//!
//! The handle and the task share one [`SolanaClient`]. The task merges
//! every subscriber's interest into the one request, sends it again when
//! any changes, and routes each update to the subscribers it names.

use std::collections::{BTreeMap, BTreeSet};
use std::future::Future;
use std::pin::Pin;
use std::sync::{Arc, Mutex, MutexGuard, OnceLock, PoisonError};
use std::time::Duration;

use tokio::sync::mpsc::error::TrySendError;
use tokio::sync::{mpsc, watch, Notify};
use tokio::time::Instant;
use tokio_stream::wrappers::ReceiverStream;
use tonic::{Code, Status, Streaming};
use yellowstone_grpc_proto::geyser::subscribe_update::UpdateOneof;
use yellowstone_grpc_proto::geyser::{
    SlotStatus, SubscribeRequest, SubscribeRequestPing, SubscribeUpdate,
};
use yellowstone_grpc_proto::prost::Message;

use super::events::{ChainEvent, Interest};
use super::subscribe::{self, Routed, To};
use crate::evm::LostCause;
use crate::logger::{Asked, ChainBeat, ChainLine, Line};
use crate::model::{AdapterError, UnixMicros};
use crate::records::RecordsLog;
use crate::runtime::millis;
use crate::secrets::endpoint::{geyser_connect, GeyserClient};
use crate::secrets::failover::{Failover, FailoverCause, Next, Stream};
use crate::secrets::{GeyserEndpoints, GeyserUrl};
use crate::supervisor::task::{current_task, Stop, TaskContext, TaskSpec};
use crate::supervisor::{Runs, TaskId, TaskKind};

/// The events one subscription's queue holds; one more ends it.
pub const QUEUE: usize = 1_024;

/// The requests waiting to be sent on one stream. Changes made together are
/// one request, so a provider that reads leaves it all but empty.
const REQUESTS: usize = 64;

/// The client's waits, injected so a test never sleeps through them.
#[derive(Clone, Copy, Debug)]
pub struct Timing {
    /// The most a connect and its subscribe take together. It bounds the
    /// TLS handshake, which the transport's own connect timeout does not.
    pub connect: Duration,
    /// How long a stream may go with no slot before it has stalled.
    pub stall: Duration,
    /// How long a stream must stay up for its entry to count as having
    /// worked. One that ends sooner has failed its place in the round, so
    /// entries that drop at once end in the backoff.
    pub settle: Duration,
    /// How often the client pings the provider.
    pub ping: Duration,
    /// How often the backup endpoint is checked, and for how long.
    pub check_every: Duration,
    pub check_for: Duration,
}

impl Default for Timing {
    fn default() -> Self {
        Self {
            connect: Duration::from_secs(10),
            stall: Duration::from_secs(5),
            settle: Duration::from_secs(10),
            ping: Duration::from_secs(15),
            check_every: Duration::from_secs(30 * 60),
            check_for: Duration::from_secs(30),
        }
    }
}

/// A chain's Geyser client: the handle every user of the chain's live
/// state holds, and what the chain's task runs. Cheap to clone.
#[derive(Clone)]
pub struct SolanaClient(Arc<Inner>);

struct Inner {
    chain: String,
    endpoints: GeyserEndpoints,
    log: Arc<dyn RecordsLog>,
    timing: Timing,
    /// Never held across an await or a log line.
    state: Mutex<State>,
    /// Set only under `state`'s lock, so a subscription is never added to a
    /// stream that has just ended.
    link: watch::Sender<Link>,
    /// Some interest changed, so the request must be sent again.
    changed: Notify,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Link {
    /// Not connected: an `open` waits.
    Down,
    Up,
}

#[derive(Default)]
struct State {
    /// The number in the next subscriber's name, never used twice.
    next: u64,
    subscribers: BTreeMap<String, Subscriber>,
    /// The latest run's stop, which outlives the run: the task can be told
    /// to stop while it waits to restart. `None` before the first run.
    stop: Option<Stop>,
    figures: Figures,
}

struct Subscriber {
    /// What the log calls it: the task that opened it, or its name.
    label: String,
    interest: Interest,
    /// Dropped to end the subscription, once `ended` holds the cause.
    events: mpsc::Sender<ChainEvent>,
    ended: Arc<OnceLock<LostCause>>,
}

/// What the heartbeat reads. The totals are never reset.
#[derive(Default)]
struct Figures {
    host: String,
    up_since: Option<Instant>,
    /// Streams that came up, the first included.
    connects: u64,
    newest_slot: Option<u64>,
    bytes: u64,
}

impl State {
    /// Whether the task was told to stop and no run has started since.
    fn stopped(&self) -> bool {
        self.stop.as_ref().is_some_and(Stop::is_set)
    }

    /// Ends the subscription `name`, its last event `cause`.
    fn end(&mut self, name: &str, cause: LostCause) -> Option<Subscriber> {
        let subscriber = self.subscribers.remove(name)?;
        let _ = subscriber.ended.set(cause);
        Some(subscriber)
    }

    fn asked(&self) -> Asked {
        let sum = |of: fn(&Interest) -> usize| {
            let total: usize = self.subscribers.values().map(|s| of(&s.interest)).sum();
            count(total)
        };
        Asked {
            subscribers: count(self.subscribers.len()),
            accounts: sum(|interest| interest.accounts.len()),
            mentions: sum(|interest| interest.mentions.len()),
        }
    }
}

fn count(n: usize) -> u64 {
    u64::try_from(n).unwrap_or(u64::MAX)
}

/// `at` and `wait` after it; a time past the clock's range reads as `at`.
fn after(at: Instant, wait: Duration) -> Instant {
    at.checked_add(wait).unwrap_or(at)
}

/// The cause as a log line names it.
fn word(cause: LostCause) -> &'static str {
    match cause {
        LostCause::Disconnected => "disconnected",
        LostCause::Failover => "failover",
        LostCause::OutOfOrder => "out of order",
        LostCause::Invalid => "invalid",
        LostCause::Stalled => "stalled",
        LostCause::Lagged => "lagged",
        LostCause::Shutdown => "shutdown",
    }
}

/// One user's subscription. Dropping it takes its interest out of the
/// stream's request.
pub struct Subscription {
    client: SolanaClient,
    name: String,
    events: mpsc::Receiver<ChainEvent>,
    ended: Arc<OnceLock<LostCause>>,
}

impl Subscription {
    /// The next event. The events queued before the subscription ended
    /// come first, then `Lost`, which every later call answers again.
    pub async fn next(&mut self) -> ChainEvent {
        match self.events.recv().await {
            Some(event) => event,
            // The cause is always set before the sender is dropped.
            None => ChainEvent::Lost(self.ended.get().copied().unwrap_or(LostCause::Disconnected)),
        }
    }

    /// Replaces the interest whole. On a subscription that has ended it
    /// does nothing: the next event says so.
    pub fn set(&self, interest: Interest) {
        if let Some(subscriber) = self.client.lock().subscribers.get_mut(&self.name) {
            subscriber.interest = interest;
            self.client.0.changed.notify_one();
        }
    }
}

impl Drop for Subscription {
    fn drop(&mut self) {
        let removed = self.client.lock().subscribers.remove(&self.name);
        if removed.is_some() {
            self.client.0.changed.notify_one();
        }
    }
}

/// Why a stream failed. `error` is the node's own words or the connect
/// error, made before the token is sent. A gRPC status's text is never
/// kept, since nothing says it does not echo the token.
struct Fault {
    cause: FailoverCause,
    lost: LostCause,
    error: String,
    /// The provider refused the request as asked, so asking another entry
    /// or asking again cannot help.
    refused: bool,
}

impl Fault {
    fn new(cause: FailoverCause, error: impl Into<String>) -> Self {
        Self {
            cause,
            lost: LostCause::Disconnected,
            error: error.into(),
            refused: false,
        }
    }

    fn stalled() -> Self {
        Self {
            lost: LostCause::Stalled,
            ..Self::new(FailoverCause::Timeout, "no slot in time")
        }
    }

    fn status(status: &Status) -> Self {
        let cause = match status.code() {
            Code::Unauthenticated | Code::PermissionDenied => FailoverCause::Auth,
            Code::ResourceExhausted => FailoverCause::RateLimit,
            Code::DeadlineExceeded => FailoverCause::Timeout,
            Code::Unavailable | Code::Cancelled | Code::Unknown => FailoverCause::Connect,
            _ => FailoverCause::Server,
        };
        Self {
            refused: status.code() == Code::InvalidArgument,
            ..Self::new(cause, format!("gRPC status {:?}", status.code()))
        }
    }
}

/// What one run of the task carries from stream to stream.
struct Session {
    /// When the stream delivered its first slot, which is when it counts
    /// as connected.
    up_at: Option<Instant>,
    /// What its last request asked for.
    asked: Asked,
    next_check: Instant,
}

/// An open stream: its client, held so the connection stays, the sender
/// its requests go out on, and its updates.
struct Open {
    _client: GeyserClient,
    requests: mpsc::Sender<SubscribeRequest>,
    updates: Streaming<SubscribeUpdate>,
}

/// Queues a changed request: whether it was queued, or the fault of a
/// provider that has stopped reading. A closed queue is a stream that has
/// ended, and reading the stream says why, so it is no fault here.
fn ask(
    requests: &mpsc::Sender<SubscribeRequest>,
    request: SubscribeRequest,
) -> Result<bool, Fault> {
    match requests.try_send(request) {
        Ok(()) => Ok(true),
        Err(TrySendError::Closed(_)) => Ok(false),
        Err(TrySendError::Full(_)) => Err(Fault::new(
            FailoverCause::Timeout,
            "the provider stopped reading requests",
        )),
    }
}

impl Open {
    /// A ping, which also answers the provider's own. A provider leaves
    /// the filters as they are on it. One that finds the queue full is
    /// dropped, since others are waiting; one on a stream that has ended
    /// is, too, which reading the stream reports.
    fn ping(&self) {
        let _ = self.requests.try_send(SubscribeRequest {
            ping: Some(SubscribeRequestPing { id: 1 }),
            ..SubscribeRequest::default()
        });
    }
}

/// When each slot was first seen on one stream.
type Arrivals = BTreeMap<u64, Instant>;

/// A check of the backup under way: the backup's arrivals, or why not.
type Check<'a> = Pin<Box<dyn Future<Output = Result<Arrivals, String>> + Send + 'a>>;

/// Notes a slot's first shred. The later statuses are left out, so a slot
/// already under way when a stream opened is never timed from one.
fn note_arrival(arrivals: &mut Arrivals, update: &SubscribeUpdate, at: Instant) {
    if let Some(UpdateOneof::Slot(slot)) = &update.update_oneof {
        if matches!(
            SlotStatus::try_from(slot.status),
            Ok(SlotStatus::SlotFirstShredReceived)
        ) {
            arrivals.entry(slot.slot).or_insert(at);
        }
    }
}

/// The slots both streams saw, and the median and 99th percentile of the
/// backup's arrival less the live one's, in microseconds.
fn compare(live: &Arrivals, backup: &Arrivals) -> (u64, Option<(i64, i64)>) {
    let micros = |gap: Duration| i64::try_from(gap.as_micros()).unwrap_or(i64::MAX);
    let mut gaps: Vec<i64> = backup
        .iter()
        .filter_map(|(slot, backup)| {
            let live = live.get(slot)?;
            Some(match backup.checked_duration_since(*live) {
                Some(later) => micros(later),
                None => 0_i64.saturating_sub(micros(live.duration_since(*backup))),
            })
        })
        .collect();
    gaps.sort_unstable();
    // The nearest rank: the smallest gap at least `percent` of them are
    // at or under.
    let rank = |percent: usize| {
        let at = gaps.len().saturating_mul(percent).div_ceil(100);
        gaps.get(at.saturating_sub(1)).copied()
    };
    (count(gaps.len()), rank(50).zip(rank(99)))
}

/// Ends the subscriptions of a run that ends any way but a stop, a panic
/// or an abort included, so none is left waiting on a stream that is gone.
struct Running<'a>(&'a SolanaClient);

impl Drop for Running<'_> {
    fn drop(&mut self) {
        if *self.0 .0.link.borrow() == Link::Up {
            self.0.down(LostCause::Disconnected);
        }
    }
}

impl SolanaClient {
    /// The client of `chain` over its Geyser list. Nothing connects until
    /// the task of [`SolanaClient::spec`] runs.
    pub fn new(
        chain: &str,
        endpoints: GeyserEndpoints,
        timing: Timing,
        log: Arc<dyn RecordsLog>,
    ) -> Self {
        Self(Arc::new(Inner {
            chain: chain.to_owned(),
            endpoints,
            log,
            timing,
            state: Mutex::default(),
            link: watch::Sender::new(Link::Down),
            changed: Notify::new(),
        }))
    }

    /// The chain's task, `id`, which owns no market and runs for good.
    pub fn spec(&self, id: TaskId) -> TaskSpec {
        let client = self.clone();
        TaskSpec::new(
            id,
            TaskKind::Ingest,
            Vec::new(),
            Runs::Forever,
            move |context: TaskContext| {
                let client = client.clone();
                async move { client.run(&context.stop).await }
            },
        )
    }

    /// Subscribes to `interest`. While the stream is down it waits until
    /// it is up; once the task is told to stop the answer is `Shutdown`,
    /// at once, until its next run starts. A reload that restarts the task
    /// can so answer a user that is not itself stopping: it checks its own
    /// stop and waits before it opens again, or fails and is restarted.
    /// A subscription that ends is opened again by its user: the client
    /// keeps no interest from one connection to the next.
    pub async fn open(&self, interest: Interest) -> Result<Subscription, LostCause> {
        let mut link = self.0.link.subscribe();
        loop {
            let stop = {
                let mut state = self.lock();
                if state.stopped() {
                    return Err(LostCause::Shutdown);
                }
                let now = *self.0.link.borrow();
                if now == Link::Up {
                    return Ok(self.add(&mut state, interest));
                }
                state.stop.clone()
            };
            let stopped = async {
                match &stop {
                    Some(stop) => stop.wait().await,
                    None => std::future::pending().await,
                }
            };
            tokio::select! {
                () = stopped => return Err(LostCause::Shutdown),
                changed = link.changed() => if changed.is_err() {
                    return Err(LostCause::Shutdown);
                }
            }
        }
    }

    fn add(&self, state: &mut State, interest: Interest) -> Subscription {
        state.next = state.next.saturating_add(1);
        // Short, for the provider's cap on a filter name's length.
        let name = format!("s{}", state.next);
        let (sender, events) = mpsc::channel(QUEUE);
        let ended = Arc::new(OnceLock::new());
        state.subscribers.insert(
            name.clone(),
            Subscriber {
                label: current_task().map_or_else(|| name.clone(), |task| task.to_string()),
                interest,
                events: sender,
                ended: Arc::clone(&ended),
            },
        );
        self.0.changed.notify_one();
        Subscription {
            client: self.clone(),
            name,
            events,
            ended,
        }
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        self.0.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn log(&self, line: ChainLine) {
        self.0.log.write(&Line::Chain(line));
    }

    /// The merged request, and what it asks for.
    fn request(&self) -> (SubscribeRequest, Asked) {
        let state = self.lock();
        let subscribers = state.subscribers.iter();
        let request = subscribe::request(subscribers.map(|(name, s)| (name.as_str(), &s.interest)));
        (request, state.asked())
    }

    /// Takes the link down, ending every subscription.
    fn down(&self, cause: LostCause) {
        let mut state = self.lock();
        self.0.link.send_replace(Link::Down);
        state.figures.up_since = None;
        for name in state.subscribers.keys().cloned().collect::<Vec<_>>() {
            state.end(&name, cause);
        }
    }

    /// Holds the chain's stream until told to stop, moving to the next
    /// entry on a failure at once. It returns an error once a whole round
    /// of entries has failed, `Auth` only when each failed on auth, and
    /// `Config` when a provider refused the request.
    async fn run(&self, stop: &Stop) -> Result<(), AdapterError> {
        let _running = Running(self);
        self.lock().stop = Some(stop.clone());
        // Wakes a waiting `open`, which then watches this run's stop.
        self.down(LostCause::Disconnected);
        let mut cursor = Failover::new(&self.0.chain, &self.0.endpoints);
        let mut url = cursor.start();
        let mut all_auth = true;
        let mut session = Session {
            up_at: None,
            asked: Asked::default(),
            next_check: after(Instant::now(), self.0.timing.check_every),
        };
        loop {
            self.lock().figures.host = url.to_string();
            session.up_at = None;
            let fault = match self.stream(url, stop, &mut session).await {
                Ok(()) => {
                    self.down(LostCause::Shutdown);
                    return Ok(());
                }
                Err(fault) => fault,
            };
            self.down(fault.lost);
            let (chain, host) = (self.0.chain.clone(), url.to_string());
            if session.up_at.is_some() {
                self.log(match fault.lost {
                    LostCause::Stalled => ChainLine::Stalled {
                        chain: chain.clone(),
                        host: host.clone(),
                        stall_ms: millis(self.0.timing.stall),
                    },
                    lost => ChainLine::Lost {
                        chain: chain.clone(),
                        host: host.clone(),
                        cause: word(lost),
                    },
                });
            }
            if session
                .up_at
                .is_some_and(|at| at.elapsed() >= self.0.timing.settle)
            {
                // Only now: an entry that gives no slot, or drops soon after
                // one, has failed its place in the round, so a list of such
                // entries ends in the backoff.
                cursor.connected();
                all_auth = true;
            } else {
                // A stream that gave a slot had its token taken.
                all_auth &= session.up_at.is_none() && fault.cause == FailoverCause::Auth;
            }
            if fault.refused {
                let asked = session.asked;
                self.log(ChainLine::Refused { chain, host, asked });
                return Err(AdapterError::Config(
                    "the Geyser provider refused the subscribe request".to_owned(),
                ));
            }
            let moved = cursor.failed(url, Stream, fault.cause);
            if let Some(detail) = moved.line {
                self.log(ChainLine::Failover {
                    chain,
                    detail,
                    error: fault.error,
                });
            }
            url = match moved.next {
                Next::Try(next) => next,
                Next::Backoff | Next::Stay if all_auth => {
                    return Err(AdapterError::Auth(
                        "every Geyser endpoint refused the token".to_owned(),
                    ))
                }
                Next::Backoff | Next::Stay => {
                    return Err(AdapterError::Failed(
                        "every Geyser endpoint failed".to_owned(),
                    ))
                }
            };
        }
    }

    /// Connects to `url` and subscribes with `first`, within the connect
    /// timeout.
    async fn connect(&self, url: &GeyserUrl, first: SubscribeRequest) -> Result<Open, Fault> {
        let (requests, receiver) = mpsc::channel(REQUESTS);
        let _ = requests.try_send(first);
        let opening = async {
            let mut client = geyser_connect(url)
                .await
                .map_err(|error| Fault::new(FailoverCause::Connect, error))?;
            let updates = client
                .subscribe(ReceiverStream::new(receiver))
                .await
                .map_err(|status| Fault::status(&status))?
                .into_inner();
            Ok(Open {
                _client: client,
                requests,
                updates,
            })
        };
        match tokio::time::timeout(self.0.timing.connect, opening).await {
            Ok(opened) => opened,
            Err(_) => Err(Fault::new(FailoverCause::Timeout, "no answer in time")),
        }
    }

    /// One stream on `url`, from its connect to its end: `Ok` once told to
    /// stop, or why it failed.
    async fn stream(
        &self,
        url: &GeyserUrl,
        stop: &Stop,
        session: &mut Session,
    ) -> Result<(), Fault> {
        let timing = self.0.timing;
        let (first, asked) = self.request();
        session.asked = asked;
        let mut sent = first.clone();
        let opened = tokio::select! {
            biased;
            () = stop.wait() => return Ok(()),
            opened = self.connect(url, first) => opened,
        };
        let mut open = opened?;
        let backup = self.backup_of(url);
        let mut check: Option<(Check<'_>, Arrivals)> = None;
        let mut unrouted_logged = false;
        let mut ping_at = after(Instant::now(), timing.ping);
        let mut stall_at = after(Instant::now(), timing.stall);
        loop {
            let may_check = session.up_at.is_some() && check.is_none() && backup.is_some();
            let checking = async {
                match &mut check {
                    Some((check, _)) => check.await,
                    None => std::future::pending().await,
                }
            };
            // In this order, so a busy stream holds up neither the stop nor
            // a changed request, and a slot already waiting is read before
            // the stall is judged.
            tokio::select! {
                biased;
                () = stop.wait() => return Ok(()),
                () = self.0.changed.notified(), if session.up_at.is_some() => {
                    let (request, asked) = self.request();
                    session.asked = asked;
                    // The same when the change was made on the last stream, or
                    // set the interest it had.
                    if request != sent && ask(&open.requests, request.clone())? {
                        sent = request;
                        self.log(ChainLine::Changed { chain: self.0.chain.clone(), asked });
                    }
                }
                () = tokio::time::sleep_until(ping_at) => {
                    open.ping();
                    ping_at = after(Instant::now(), timing.ping);
                }
                message = open.updates.message() => {
                    let update = match message {
                        Ok(Some(update)) => update,
                        Ok(None) => {
                            let error = "the provider ended the stream";
                            return Err(Fault::new(FailoverCause::Connect, error));
                        }
                        Err(status) => return Err(Fault::status(&status)),
                    };
                    let now = Instant::now();
                    if let Some((_, live)) = &mut check {
                        note_arrival(live, &update, now);
                    }
                    if matches!(update.update_oneof, Some(UpdateOneof::Ping(_))) {
                        open.ping();
                    }
                    if self.received(url, &update, &mut session.up_at) {
                        stall_at = after(now, timing.stall);
                    } else if now >= stall_at {
                        // Updates with no slot among them, arriving so fast
                        // that the timer below is never reached.
                        return Err(Fault::stalled());
                    }
                    if let Some(routed) = subscribe::route(update, UnixMicros::now()) {
                        let unnamed = matches!(&routed.to, To::Named(names) if names.is_empty());
                        if unnamed && !std::mem::replace(&mut unrouted_logged, true) {
                            self.log(ChainLine::Unrouted {
                                chain: self.0.chain.clone(),
                                host: url.to_string(),
                            });
                        }
                        self.deliver(&routed);
                    }
                }
                arrivals = checking => {
                    if let (Some((_, live)), Some(backup)) = (check.take(), backup) {
                        self.checked(url, backup, &live, arrivals);
                    }
                }
                () = tokio::time::sleep_until(session.next_check), if may_check => {
                    session.next_check = after(Instant::now(), timing.check_every);
                    check = backup.map(|backup| {
                        let check: Check<'_> = Box::pin(self.backup_arrivals(backup));
                        (check, Arrivals::new())
                    });
                }
                () = tokio::time::sleep_until(stall_at) => {
                    return Err(Fault::stalled());
                }
            }
        }
    }

    /// Counts `update` and answers whether it carries a slot. The first
    /// that does brings the link up.
    fn received(
        &self,
        url: &GeyserUrl,
        update: &SubscribeUpdate,
        up_at: &mut Option<Instant>,
    ) -> bool {
        let slot = match &update.update_oneof {
            Some(UpdateOneof::Slot(slot)) => Some(slot.slot),
            Some(UpdateOneof::BlockMeta(meta)) => Some(meta.slot),
            _ => None,
        };
        let mut state = self.lock();
        let figures = &mut state.figures;
        figures.bytes = figures.bytes.saturating_add(count(update.encoded_len()));
        figures.newest_slot = figures.newest_slot.max(slot);
        if slot.is_none() || up_at.is_some() {
            return slot.is_some();
        }
        *up_at = Some(Instant::now());
        figures.up_since = *up_at;
        // Afresh on each stream, so one false slot ends with the stream
        // that gave it.
        figures.newest_slot = slot;
        figures.connects = figures.connects.saturating_add(1);
        self.0.link.send_replace(Link::Up);
        drop(state);
        self.log(ChainLine::Connected {
            chain: self.0.chain.clone(),
            host: url.to_string(),
        });
        true
    }

    /// Queues the event for its subscribers. One whose queue is full, or
    /// whose update could not be read, ends alone.
    fn deliver(&self, routed: &Routed) {
        let mut state = self.lock();
        let send = |subscriber: &Subscriber| match &routed.event {
            ChainEvent::Lost(cause) => Err(*cause),
            event => subscriber
                .events
                .try_send(event.clone())
                .map_err(|_| LostCause::Lagged),
        };
        let failed: Vec<(String, LostCause)> = match &routed.to {
            To::Every => state
                .subscribers
                .iter()
                .filter_map(|(name, s)| Some((name.clone(), send(s).err()?)))
                .collect(),
            // A name no longer held is one that ended with updates still
            // on their way. A name given twice is told once.
            To::Named(names) => names
                .iter()
                .collect::<BTreeSet<_>>()
                .into_iter()
                .filter_map(|name| {
                    let subscriber = state.subscribers.get(name)?;
                    Some((name.clone(), send(subscriber).err()?))
                })
                .collect(),
        };
        let ended: Vec<(Subscriber, LostCause)> = failed
            .into_iter()
            .filter_map(|(name, cause)| Some((state.end(&name, cause)?, cause)))
            .collect();
        drop(state);
        for (subscriber, cause) in ended {
            self.0.changed.notify_one();
            self.log(ChainLine::Ended {
                chain: self.0.chain.clone(),
                subscriber: subscriber.label,
                cause: word(cause),
                error: routed.invalid,
            });
        }
    }

    /// The entry a failure of `url` would move to, or `None` in a list of
    /// one.
    fn backup_of(&self, url: &GeyserUrl) -> Option<&GeyserUrl> {
        let entries = || self.0.endpoints.iter();
        let next = entries().skip_while(|e| !std::ptr::eq(*e, url)).nth(1);
        next.or_else(|| entries().next())
            .filter(|next| !std::ptr::eq(*next, url))
    }

    /// Opens `backup` for slots alone and notes their arrivals until the
    /// check's time is up.
    async fn backup_arrivals(&self, backup: &GeyserUrl) -> Result<Arrivals, String> {
        let mut slots_only = subscribe::request([]);
        slots_only.blocks_meta.clear();
        let opened = self.connect(backup, slots_only).await;
        let mut open = opened.map_err(|fault| fault.error)?;
        let mut arrivals = Arrivals::new();
        let end = after(Instant::now(), self.0.timing.check_for);
        // The clock is read each time round, since a wait that is always
        // ready never times out.
        while Instant::now() < end {
            let Ok(message) = tokio::time::timeout_at(end, open.updates.message()).await else {
                break;
            };
            match message {
                Ok(Some(update)) => {
                    note_arrival(&mut arrivals, &update, Instant::now());
                    if matches!(update.update_oneof, Some(UpdateOneof::Ping(_))) {
                        open.ping();
                    }
                }
                Ok(None) => return Err("the provider ended the stream".to_owned()),
                Err(status) => return Err(Fault::status(&status).error),
            }
        }
        Ok(arrivals)
    }

    /// A finished check's one line.
    fn checked(
        &self,
        url: &GeyserUrl,
        backup: &GeyserUrl,
        live: &Arrivals,
        arrivals: Result<Arrivals, String>,
    ) {
        let (chain, backup) = (self.0.chain.clone(), backup.to_string());
        self.log(match arrivals {
            Ok(arrivals) => {
                let (slots, median_p99_us) = compare(live, &arrivals);
                ChainLine::BackupChecked {
                    chain,
                    host: url.to_string(),
                    backup,
                    slots,
                    median_p99_us,
                }
            }
            Err(error) => ChainLine::BackupCheckFailed {
                chain,
                backup,
                error,
            },
        });
    }
}

/// The heartbeat's view of one chain's client: it remembers the totals it
/// last printed and prints the difference.
pub struct ChainWatch {
    client: SolanaClient,
    reconnects_printed: u64,
    bytes_printed: u64,
}

impl ChainWatch {
    pub fn new(client: SolanaClient) -> Self {
        Self {
            client,
            reconnects_printed: 0,
            bytes_printed: 0,
        }
    }

    /// The `heartbeat chain` line of beat `n`, or `None` while the chain's
    /// task has not started or has been told to stop.
    pub fn beat(&mut self, n: u64) -> Option<Line> {
        let state = self.client.lock();
        let figures = &state.figures;
        if state.stop.is_none() || state.stopped() {
            return None;
        }
        let reconnects = figures.connects.saturating_sub(1);
        let interests = state.subscribers.values().map(|s| &s.interest);
        let addresses: BTreeSet<_> = interests
            .flat_map(|i| i.accounts.iter().chain(&i.mentions))
            .collect();
        let beat = ChainBeat {
            n,
            chain: self.client.0.chain.clone(),
            host: figures.host.clone(),
            up_secs: figures.up_since.map(|since| since.elapsed().as_secs()),
            reconnects: reconnects.saturating_sub(self.reconnects_printed),
            newest_slot: figures.newest_slot,
            addresses: count(addresses.len()),
            bytes_received: figures.bytes.saturating_sub(self.bytes_printed),
        };
        self.reconnects_printed = reconnects;
        self.bytes_printed = figures.bytes;
        Some(Line::Chain(ChainLine::Heartbeat(beat)))
    }
}

impl std::fmt::Debug for ChainWatch {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ChainWatch")
            .field("chain", &self.client.0.chain)
            .finish_non_exhaustive()
    }
}

#[cfg(test)]
mod tests;
