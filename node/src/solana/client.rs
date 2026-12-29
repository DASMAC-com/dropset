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

use tokio::sync::{mpsc, watch, Notify};
use tokio::time::Instant;
use tokio_stream::wrappers::UnboundedReceiverStream;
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
use crate::secrets::endpoint::{geyser_connect, GeyserClient};
use crate::secrets::failover::{Failover, FailoverCause, Next, Stream};
use crate::secrets::{GeyserEndpoints, GeyserUrl};
use crate::supervisor::task::{current_task, Stop, TaskContext, TaskSpec};
use crate::supervisor::{Runs, TaskId, TaskKind};

/// The events one subscription's queue holds; one more ends it.
pub const QUEUE: usize = 1_024;

/// The client's waits, injected so a test never sleeps through them.
#[derive(Clone, Copy, Debug)]
pub struct Timing {
    /// The most a connect and its subscribe take together. It bounds the
    /// TLS handshake, which the transport's own connect timeout does not.
    pub connect: Duration,
    /// How long a stream may go with no slot before it has stalled.
    pub stall: Duration,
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
    /// The task was told to stop: an `open` is refused.
    Stopped,
}

#[derive(Default)]
struct State {
    /// The number in the next subscriber's name, never used twice.
    next: u64,
    subscribers: BTreeMap<String, Subscriber>,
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
    /// Whether the task has started and has not been told to stop.
    running: bool,
    host: String,
    up_since: Option<Instant>,
    /// Streams that came up, the first included.
    connects: u64,
    newest_slot: Option<u64>,
    bytes: u64,
}

impl State {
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

/// How one stream ended.
enum End {
    /// The task was told to stop.
    Stopped,
    Failed(Fault),
}

/// Why a stream failed. `error` is the node's own words or the connect
/// error, which names no more than the host; a provider's own text is
/// never kept, since nothing says it does not echo the token.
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
    /// Whether the stream delivered a slot, so counts as connected.
    up: bool,
    /// What its last request asked for.
    asked: Asked,
    next_check: Instant,
}

/// An open stream: its client, held so the connection stays, the sender
/// its requests go out on, and its updates.
struct Open {
    _client: GeyserClient,
    requests: mpsc::UnboundedSender<SubscribeRequest>,
    updates: Streaming<SubscribeUpdate>,
}

impl Open {
    /// A ping, which also answers the provider's own. A provider leaves
    /// the filters as they are on it. A failed send is a stream that has
    /// ended, which reading it reports.
    fn ping(&self) {
        let _ = self.requests.send(SubscribeRequest {
            ping: Some(SubscribeRequestPing { id: 1 }),
            ..SubscribeRequest::default()
        });
    }
}

/// When each slot was first seen on one stream.
type Arrivals = BTreeMap<u64, Instant>;

/// A check of the backup under way: the backup's arrivals, or why not.
type Check<'a> = Pin<Box<dyn Future<Output = Result<Arrivals, String>> + Send + 'a>>;

/// Notes the first status of a slot. The later statuses are left out, so a
/// slot already under way when a stream opened is never timed from one.
fn note_arrival(arrivals: &mut Arrivals, update: &SubscribeUpdate, at: Instant) {
    if let Some(UpdateOneof::Slot(slot)) = &update.update_oneof {
        if matches!(
            SlotStatus::try_from(slot.status),
            Ok(SlotStatus::SlotFirstShredReceived | SlotStatus::SlotCreatedBank)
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
            self.0.down(Link::Down, LostCause::Disconnected);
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
    /// it is up; once the task is told to stop the answer is `Shutdown`.
    /// A subscription that ends is opened again by its user: the client
    /// keeps no interest from one connection to the next.
    pub async fn open(&self, interest: Interest) -> Result<Subscription, LostCause> {
        let mut link = self.0.link.subscribe();
        loop {
            {
                let mut state = self.lock();
                let now = *self.0.link.borrow();
                match now {
                    Link::Up => return Ok(self.add(&mut state, interest)),
                    Link::Stopped => return Err(LostCause::Shutdown),
                    Link::Down => {}
                }
            }
            if link.changed().await.is_err() {
                return Err(LostCause::Shutdown);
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

    /// Takes the link down or to its stop, ending every subscription.
    fn down(&self, link: Link, cause: LostCause) {
        let mut state = self.lock();
        self.0.link.send_replace(link);
        state.figures.up_since = None;
        state.figures.running = link != Link::Stopped;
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
        self.down(Link::Down, LostCause::Disconnected);
        let mut cursor = Failover::new(&self.0.chain, &self.0.endpoints);
        let mut url = cursor.start();
        let mut all_auth = true;
        let mut session = Session {
            up: false,
            asked: Asked::default(),
            next_check: after(Instant::now(), self.0.timing.check_every),
        };
        loop {
            self.lock().figures.host = url.to_string();
            session.up = false;
            let fault = match self.stream(url, stop, &mut session).await {
                End::Stopped => {
                    self.down(Link::Stopped, LostCause::Shutdown);
                    return Ok(());
                }
                End::Failed(fault) => fault,
            };
            self.down(Link::Down, fault.lost);
            let (chain, host) = (self.0.chain.clone(), url.to_string());
            if session.up {
                // Only now: an entry that connects and gives no slot has
                // failed its place in the round, so a list of such entries
                // ends in the backoff.
                cursor.connected();
                self.log(match fault.lost {
                    LostCause::Stalled => ChainLine::Stalled {
                        chain: chain.clone(),
                        host: host.clone(),
                        stall_ms: u64::try_from(self.0.timing.stall.as_millis())
                            .unwrap_or(u64::MAX),
                    },
                    lost => ChainLine::Lost {
                        chain: chain.clone(),
                        host: host.clone(),
                        cause: word(lost),
                    },
                });
                all_auth = true;
            } else {
                all_auth &= fault.cause == FailoverCause::Auth;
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
        let (requests, receiver) = mpsc::unbounded_channel();
        let _ = requests.send(first);
        let opening = async {
            let mut client = geyser_connect(url)
                .await
                .map_err(|error| Fault::new(FailoverCause::Connect, error))?;
            let updates = client
                .subscribe(UnboundedReceiverStream::new(receiver))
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

    /// One stream on `url`, from its connect to its end.
    async fn stream(&self, url: &GeyserUrl, stop: &Stop, session: &mut Session) -> End {
        let timing = self.0.timing;
        let (first, asked) = self.request();
        session.asked = asked;
        let opened = tokio::select! {
            biased;
            () = stop.wait() => return End::Stopped,
            opened = self.connect(url, first) => opened,
        };
        let mut open = match opened {
            Ok(open) => open,
            Err(fault) => return End::Failed(fault),
        };
        let backup = self.backup_of(url);
        let mut check: Option<(Check<'_>, Arrivals)> = None;
        let mut unrouted_logged = false;
        let mut ping_at = after(Instant::now(), timing.ping);
        let mut stall_at = after(Instant::now(), timing.stall);
        loop {
            let may_check = session.up && check.is_none() && backup.is_some();
            let checking = async {
                match &mut check {
                    Some((check, _)) => check.await,
                    None => std::future::pending().await,
                }
            };
            // In this order, so a busy stream holds up neither the stop nor
            // a changed request, and a stall is found only with no update
            // waiting.
            tokio::select! {
                biased;
                () = stop.wait() => return End::Stopped,
                () = self.0.changed.notified(), if session.up => {
                    let (request, asked) = self.request();
                    session.asked = asked;
                    let _ = open.requests.send(request);
                    self.log(ChainLine::Changed { chain: self.0.chain.clone(), asked });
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
                            return End::Failed(Fault::new(FailoverCause::Connect, error));
                        }
                        Err(status) => return End::Failed(Fault::status(&status)),
                    };
                    let now = Instant::now();
                    if let Some((_, live)) = &mut check {
                        note_arrival(live, &update, now);
                    }
                    if matches!(update.update_oneof, Some(UpdateOneof::Ping(_))) {
                        open.ping();
                    }
                    if self.received(url, &update, &mut session.up) {
                        stall_at = after(now, timing.stall);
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
                    return End::Failed(Fault {
                        lost: LostCause::Stalled,
                        ..Fault::new(FailoverCause::Timeout, "no slot in time")
                    });
                }
            }
        }
    }

    /// Counts `update` and answers whether it carries a slot. The first
    /// that does brings the link up.
    fn received(&self, url: &GeyserUrl, update: &SubscribeUpdate, up: &mut bool) -> bool {
        let slot = match &update.update_oneof {
            Some(UpdateOneof::Slot(slot)) => Some(slot.slot),
            Some(UpdateOneof::BlockMeta(meta)) => Some(meta.slot),
            _ => None,
        };
        let mut state = self.lock();
        let figures = &mut state.figures;
        figures.bytes = figures.bytes.saturating_add(count(update.encoded_len()));
        figures.newest_slot = figures.newest_slot.max(slot);
        if slot.is_none() || *up {
            return slot.is_some();
        }
        *up = true;
        figures.up_since = Some(Instant::now());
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
            // on their way.
            To::Named(names) => names
                .iter()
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
        while let Ok(message) = tokio::time::timeout_at(end, open.updates.message()).await {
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
        if !figures.running {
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
