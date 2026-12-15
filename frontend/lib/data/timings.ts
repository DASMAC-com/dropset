// Centralized timing / capacity constants. Keep values that get tuned
// together close together — when a value changes, the surrounding context
// (and any other constants that depend on it) is easier to spot.

// ───────────── DFlow ─────────────

// Idle window after an input change before the quote fetch fires. Keeps
// typing from emitting one request per keystroke.
export const QUOTE_DEBOUNCE_MS = 500;
// Auto-refresh cadence after a successful fetch. 2 s gives a fresh route
// view while leaving plenty of bucket headroom for typing bursts.
export const QUOTE_REFRESH_MS = 2_000;

// DFlow's developer endpoint uses a token-bucket rate limiter
// (capacity 60, refill ~1/sec). Capacity-refill is documented at
// https://docs.dflow.net (dev endpoint); refill is empirical.
export const DFLOW_BUCKET_CAPACITY = 60;
export const DFLOW_REFILL_PER_SEC = 1;

// The keyed routes limit each caller twice (lib/server/clientLimit.ts): as a
// person, by session cookie, and as a room, by address. A room holds
// ROOM_SIZE people: several phones on one Wi-Fi share an address, so its
// bucket is ROOM_SIZE person buckets, both in capacity and in refill.
export const ROOM_SIZE = 10;
const withRoom = (person: { capacity: number; refillPerSec: number }) => ({
  person,
  room: {
    capacity: person.capacity * ROOM_SIZE,
    refillPerSec: person.refillPerSec * ROOM_SIZE,
  },
});

// Per-person limits on the keyed /api/dflow/* routes, sized from the app's
// own call rate. A visible tab quotes once per QUOTE_REFRESH_MS (0.5/s) and
// typing at most once per QUOTE_DEBOUNCE_MS (2/s): a 1/s refill carries two
// steady tabs, and the capacity carries half a minute of continuous
// retyping. /order is one call per swap submitted, so five back to back and
// one per 10 s after is far past a person's pace.
export const DFLOW_PROXY_QUOTE_LIMIT = withRoom({
  capacity: 30,
  refillPerSec: 1,
});
export const DFLOW_PROXY_ORDER_LIMIT = withRoom({
  capacity: 5,
  refillPerSec: 0.1,
});

// Per-person limit on the keyed /api/jupiter/search route. A tab makes one
// call per 100 mints per TOKEN_INFO_REFRESH_MS (10 s), so a refill of one
// per 2 s is five times a page's need, and the capacity carries a burst of
// page loads. A shared cache hit (JUPITER_SEARCH_CACHE_CONTROL) never
// reaches the route, so it spends no token.
export const JUPITER_PROXY_SEARCH_LIMIT = withRoom({
  capacity: 10,
  refillPerSec: 0.5,
});
// The platform cache's hold on a Jupiter search 200: every tab asking the
// same sorted query within 10 s shares one upstream call, and a stale copy
// is served for 20 s more while one call refreshes it.
export const JUPITER_SEARCH_CACHE_CONTROL =
  "public, s-maxage=10, stale-while-revalidate=20";

// Per-person limits on the keyed /api/rpc route, sized from headless drives
// against a stand-in upstream (`make frontend-keyed-check`, with
// KEYED_CHECK_PAGE). With the market feed on, a loaded /swap tab reads about
// 0.1 calls a second through the route; /vaults is the heaviest page, about
// 80 calls in its first seconds (at most 59 in any 2 s) and about 2.6 a
// second after. The capacity carries one /vaults load with room to spare,
// and the 4/s refill runs a /vaults tab after it without a refusal; past
// either, the extra calls fail over to the public endpoint. Sends spend their
// own buckets: five back to back and one per 5 s after, a person's pace with
// room for a retry.
export const RPC_PROXY_READ_LIMIT = withRoom({
  capacity: 120,
  refillPerSec: 4,
});
export const RPC_PROXY_SEND_LIMIT = withRoom({
  capacity: 5,
  refillPerSec: 0.2,
});

// The keyed websocket relay, `GET /api/rpc/ws` (lib/server/rpcRelay.ts). A
// tab opens one socket, so four per person carries a few tabs; the room is
// ROOM_SIZE people's worth, and the instance ceiling (overridable with
// RPC_RELAY_MAX_SOCKETS) keeps the provider's concurrent-connection cap (150
// on Helius's Developer plan) out of reach of one instance. The ping keeps
// the provider's socket alive: Helius closes one idle for 10 minutes and asks
// for a ping at least once a minute.
export const RPC_RELAY_SOCKETS_PER_PERSON = 4;
export const RPC_RELAY_SOCKETS_PER_ROOM =
  RPC_RELAY_SOCKETS_PER_PERSON * ROOM_SIZE;
export const RPC_RELAY_MAX_SOCKETS_DEFAULT = 100;
export const RPC_RELAY_PING_MS = 30_000;
// Upgrades are rate limited too, so a client cannot open and close sockets
// in a loop, each one a fresh handshake to the provider on the key. A tab
// reconnects once a socket lifetime (below) and a few times when its feed
// retries a failing relay, so ten back to back and one per 10 s after is
// well past a person's pace.
export const RPC_RELAY_UPGRADE_LIMIT = withRoom({
  capacity: 10,
  refillPerSec: 0.1,
});
// Each socket's message budget, besides the subscription cap: it bounds the
// calls one socket sends upstream and, with the open wait below, the messages
// queued before the upstream opens. A tab subscribes and unsubscribes a
// handful of times a minute, and its client pings once per 5 s of silence.
export const RPC_RELAY_MESSAGE_LIMIT = { capacity: 16, refillPerSec: 0.5 };
// How long the upstream socket may take to open before the pair is closed.
export const RPC_RELAY_UPSTREAM_OPEN_MS = 10_000;
// The relay closes each pair itself just before the function's maximum
// duration (300 s, app/api/rpc/ws/route.ts), so its slot is handed back on
// the relay's own close rather than on whatever the platform's cut does.
export const RPC_RELAY_LIFETIME_MS = 290_000;

// Defensive floor for projected `remaining` tokens. Drop below this and
// the timer defers another cycle rather than risk a 429.
export const MIN_TOKENS_TO_FETCH = 3;
// Hold off until projected remaining reaches this many tokens after a 429.
export const RECOVERY_TOKEN_TARGET = 10;

// Swap-confirmation polling. The timeout outlasts a blockhash's validity
// window (~150 blocks, roughly 60–90 s), so an unseen transaction normally
// reaches its expiry verdict before the "unknown" outcome fires.
export const SWAP_CONFIRMATION_TIMEOUT_MS = 120_000;
export const SWAP_CONFIRMATION_POLL_MS = 500;

// Attempts to fetch a confirmed swap's transaction metadata before giving up
// and reporting its realized fill as unreadable. A transaction is readable by
// signature status a beat before `getTransaction` will return it, so a first
// null is ordinary rather than an answer; this rides out that beat without
// waiting out a node that has genuinely lost the transaction. It reuses
// SWAP_CONFIRMATION_POLL_MS above as its cadence — the two are deliberately
// the same interval, though they answer different questions.
export const REALIZED_FILL_MAX_ATTEMPTS = 4;

// Outer-edge timeout for the /order fetch. Long enough to absorb a slow
// quote-time route build, short enough that a hung endpoint surfaces as a
// retryable error rather than sticking the UI in "Preparing swap…".
export const DFLOW_ORDER_TIMEOUT_MS = 20_000;

// ───────────── Jupiter / pricing ─────────────

// 10 s refresh cadence — empirically matches Jupiter's own server-side
// update rate for /tokens/v2/search.
export const TOKEN_INFO_REFRESH_MS = 10_000;
// How old a cached price may be and still serve a page mount, so navigating
// swap → vaults → swap shows what is held instead of refetching it. The
// page's next refresh tick replaces it.
export const TOKEN_INFO_TTL_MS = 30_000;
// A refresh tick fetches again anything older than this. Kept at half the
// refresh interval so the boundary tick is never skipped by the dedupe check.
export const TOKEN_INFO_TICK_MAX_AGE_MS = 5_000;
// Hard cap on every Jupiter token-info fetch. Long enough to ride out an
// occasional slow response, short enough that a hung endpoint can't pin
// the in-flight cache slot for the lifetime of the page.
export const JUPITER_FETCH_TIMEOUT_MS = 10_000;

// ───────────── Balances ─────────────

// Delay between the immediate post-swap balance fetch and a follow-up
// refresh. Absorbs RPC propagation lag between confirmation status and
// account state.
export const BALANCE_REFETCH_DELAY_MS = 1_500;

// ───────────── Recent fills ─────────────

// The least time between two of the trades tape's `getTransaction` reads, so
// it sends at most two a second however busy the program is. Notifications
// arriving faster than that are dropped, oldest first (useRecentFills.ts).
export const RECENT_FILLS_READ_SPACING_MS = 500;

// The longest one of those reads may run before it is abandoned and the queue
// moves to the next fill, so a read that never settles cannot freeze the tape.
// Matches the genesis check's 10 s: a healthy `getTransaction` answers well
// inside it, and a hung one is counted as a network failure by the breaker.
export const RECENT_FILLS_READ_TIMEOUT_MS = 10_000;

// ───────────── Order book ─────────────

// The market feed (lib/eclob/marketFeed.ts): one `accountSubscribe` on the
// shown market's account replaces the book and quote polls, so a healthy tab
// sends only the safety-net read below, about 0.07 requests a second, plus the
// chain clock's throttled getBlockTime.

// How often the held bytes are re-decoded against both clocks, so a level
// expires on screen between pushes. Local work only: no request.
export const ORDER_BOOK_DECODE_MS = 1_000;
// A getAccountInfo while the subscription is live, repairing a lost
// notification within this window.
export const MARKET_FEED_SAFETY_NET_MS = 15_000;
// How long a feed with no consumers (or in a hidden tab) stays open, so
// leaving the swap page and returning shows the last book at once and sends
// nothing.
export const MARKET_FEED_LINGER_MS = 30_000;
// Consecutive socket failures before the feed falls back to polling.
export const MARKET_FEED_SOCKET_FAILURES = 3;
// The fallback's getAccountInfo cadence: 3 s against a remote endpoint, about
// 0.33 requests a second, and 1 s against a local validator.
export const MARKET_FEED_POLL_REMOTE_MS = 3_000;
export const MARKET_FEED_POLL_LOCAL_MS = 1_000;
// How soon a quote tick looks again when the feed has not read the account
// yet. Local only: it waits on the feed, not on the network.
export const MARKET_FEED_WAIT_MS = 250;
// While polling, how often the feed tries the socket again.
export const MARKET_FEED_SOCKET_RETRY_MS = 60_000;
// The shortest span between two slot anchors that yields a pace reading for
// the slot estimate. Two anchors a beat apart share a slot and would read as
// a stalled chain.
export const SLOT_PACE_MIN_SPAN_MS = 2_000;
// How many extra reads, SLOT_PACE_MIN_SPAN_MS apart, a new feed takes to learn
// that pace before falling back on the safety net's anchors. Paid once per
// feed: a few requests, not a cadence.
export const SLOT_PACE_EARLY_READS = 3;
// How far, in slots, an update may land past the feed's slot estimate (once it
// has a pace) before it is dropped as bad. 150 slots is about a minute at
// 400 ms a slot. Endpoints agree on the finalized slot within a few dozen
// slots and the estimate runs slightly ahead by design, so an honest update
// never lands this far out, while a lagging endpoint's jump overshoots it by
// far more.
export const MARKET_FEED_SLOT_SKEW_MAX = 150;
// How many suspect updates, with no accepted one between, overturn the feed's
// view: older ones from the source that set the slot floor reset it to the
// newest of them, and ones past the estimate restart it at the last. One older
// update is routine (a snapshot racing a notification), and a single
// endpoint's finalized slot never goes back, so three mean the floor is the
// bad read: under a minute of safety-net reads, nine seconds of polls, or
// three account changes when a push set it. Another source's older updates
// never count: that endpoint is lagging.
export const MARKET_FEED_FLOOR_RESET_RUN = 3;

// ───────────── Vaults ─────────────

// Re-read cadence for the live vaults table: one market-account resolve per
// roster pair, plus one batched depositor read when a wallet is connected.
// Reserves move with every fill, but a vaults table is browsed, not traded
// from, so it refreshes far slower than the book.
export const VAULTS_REFRESH_MS = 15_000;

// ───────────── Expiry gate clock ─────────────

// How far the visitor's device clock may sit from cluster time before the
// book starts being gated on the chain-derived estimate instead
// (lib/eclob/chainClock). Sized between the two error scales it separates:
// an NTP-synced device is within a second or so, and `getBlockTime` — a
// stake-weighted mean of vote timestamps — carries noise of its own, while
// the skew actually worth correcting runs to tens of seconds. Below this the
// reading is ignored outright, so the band buys immunity to measurement
// noise, not exactness. Note it exceeds the safety margin below, so a device
// sitting just inside it still misjudges a level — by the difference between
// the two, 3 s, rather than the full 5.
export const CLOCK_SKEW_TOLERANCE_SECS = 5;

// Where the correction reaches 100%. Between the tolerance and here it is
// phased in proportionally, which is what keeps the gate a continuous
// function of a noisy reading rather than a cliff at the tolerance edge —
// see the ramp discussion in lib/eclob/chainClock.ts. Sized to clear
// `getBlockTime`'s own ~1 s quantization by a wide margin while staying well
// below the tens of seconds of real skew the correction exists for, so a
// genuinely broken clock is still corrected in full.
export const CLOCK_SKEW_FULL_CORRECTION_SECS = 10;

// Forward nudge applied to the gate whichever clock it ends up using, so a
// level inside its last moments is dropped here rather than quoted and then
// dropped by the engine mid-swap. Covers the order book's 1 s re-decode tick;
// on the 2 s quote path it is the tick alone, which is why it is a nudge
// rather than a guarantee. The two directions are not
// symmetric — briefly under-showing a dying level costs a sliver of displayed
// depth, while over-showing one costs the taker a swap that soft-reverts: it
// moves no funds but still spends the network fee, and the rent for a
// first-time output ATA (created by a separate instruction that the swap's
// own rollback does not reach).
export const CLOCK_SAFETY_MARGIN_SECS = 2;

// How long one chain reading serves before another is taken. Skew drifts at
// parts-per-million, so a reading stays good far longer than a poll tick —
// and without this every consumer's tick would issue its own `getBlockTime`,
// which on the swap page (a 1 s book re-decode plus a 2 s quote tick) is ~1.5
// calls a second of a method several providers rate-limit or disable. One
// reading serves every consumer until it ages out.
export const CLOCK_RESYNC_INTERVAL_SECS = 30;

// Plausibility window a `getBlockTime` reading must land inside before it is
// allowed to become an offset. What this catches is a unit error — a node
// answering in milliseconds reads ~1.7e12 where a unix second is ~1.7e9 —
// along with structural garbage (zero, negative, NaN). Deliberately wide
// rather than tight: a range check cannot separate a plausible-but-wrong
// second-scale timestamp from a correct one, so narrowing the window catches
// no additional realistic failure and only risks a long-lived build
// rejecting good readings once it ages past the ceiling. The floor is
// 2025-01-01 — this code did not exist before it, so no block it can be
// shown was produced earlier — and the ceiling 2100-01-01.
export const CLOCK_PLAUSIBLE_MIN_UNIX = 1_735_689_600;
export const CLOCK_PLAUSIBLE_MAX_UNIX = 4_102_444_800;

// ───────────── Expiry gate slot ─────────────

// The slot domain's counterpart to CLOCK_SAFETY_MARGIN_SECS, and it exists for
// the same asymmetry: expiry is dual-domain, so a gate that corrects only the
// wall half still over-shows depth through the slot half.
//
// The slot the gate is handed is read at `finalized` commitment, which is
// already behind the head the engine will judge against, and the transaction
// then takes further slots to land. Left uncorrected the slot conjunct
// systematically reports levels as more alive than they are — hiding exactly
// the dying depth the wall margin was added to hide, and on the swap path
// sizing the `minOut` that the same stale reading then makes unreachable.
//
// Two slots of commitment lag plus two of landing. The lag holds only under
// Alpenglow, where `finalized` trails head by about a slot; before it,
// finalization took about 32 slots.
//
// Deliberately sized *in slots* rather than derived from the seconds margin
// by a slot-duration conversion: SIMD-0525 stages slots 400 → 200 ms without touching
// `unix_timestamp` (docs/program/set-reference-price.md), so any such
// conversion would silently re-scale this margin at the switch — and the
// two domains are meant to answer different failure modes, not to be two
// spellings of one.
//
// Small enough that it cannot blank a healthy book: the tightest slot TIF the
// maker ladder writes is 240 slots (bots/maker-bot's DEFAULT_LADDER), so this
// spends ~2% of it, and that ladder is itself held to "the slot conjunct must
// never govern a healthy book" by a test in the same file.
export const SLOT_SAFETY_MARGIN_SLOTS = 4;

// ───────────── RPC backoff and breaker ─────────────

// The one backoff curve (lib/backoff.ts): after the nth consecutive failure
// the delay is min(cap, base · 2^(n-1)), never below the base, and the wait a
// uniform draw between half the delay and the whole of it, so tabs that
// failed together do not retry together. A poll chain's base is its own
// interval; everything else starts here. Every retry timer that waits on the
// RPC endpoint uses it: a breaker's open window, the trades tape's and the
// market feed's re-subscribes, a failed balance fetch's retry, the pair-market
// probe, the cluster gate's genesis probe and MetaMask's endpoint check.
export const BACKOFF_BASE_MS = 2_000;
// Where the curve stops growing against a remote endpoint: at most one trial
// call every 30 to 60 s is what a blocked provider sees from a tab (calls for
// a transaction in flight aside).
export const BACKOFF_REMOTE_CAP_MS = 60_000;
// The cap against a loopback validator. `make demo` brings the frontend up
// before the validator listens, so the first reads fail purely because
// nothing is there yet; a 4 s ceiling has the page up within a beat of it.
export const BACKOFF_LOOPBACK_CAP_MS = 4_000;

// Consecutive network failures, timeouts or 5xx answers that open an
// endpoint's breaker. A 403 or 429 opens it at once: the provider has said
// no. Three rides out a single dropped request, or a laptop waking.
export const BREAKER_NETWORK_FAILURE_THRESHOLD = 3;
// When a breaker closes, every poll chain whose last tick failed restarts
// after a uniform draw up to this, so recovery is prompt rather than one
// synchronized burst at the endpoint that just recovered.
export const BREAKER_RECOVERY_JITTER_MS = 2_000;
// How long a breaker's trial call may stay unanswered before it counts as a
// failed trial and the breaker reopens on its next window. Matches the
// genesis read's own timeout below: a trial that hangs must not hold every
// other call behind it.
export const BREAKER_TRIAL_TIMEOUT_MS = 10_000;
// The most a provider's `Retry-After` may stretch an open window. It is a
// floor on the curve, not a ceiling, so a garbled or hostile value would
// otherwise pause the tab for good.
export const BREAKER_RETRY_AFTER_MAX_MS = 300_000;

// How long a genesis read may hang before it counts as unreadable and is
// asked again. Every call through an endpoint waits on its check, so one
// that never answers must not stall the app for the page load.
export const CLUSTER_CHECK_TIMEOUT_MS = 10_000;

// ───────────── UI feedback ─────────────

// How long the clipboard-copy "Copied!" feedback stays on screen.
export const COPY_FEEDBACK_DURATION_MS = 1_500;

// Background flash duration in useFlashOnChange. Layered with NumberFlow
// to highlight which cell just updated on a refresh tick.
export const FLASH_DURATION_MS = 1_000;
