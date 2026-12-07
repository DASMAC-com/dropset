"use client";

import type { EclobRoute } from "@dropset/sdk";
import type { SolanaClientRuntime } from "@solana/client";
import {
  type Address,
  getBase64Encoder,
  isSolanaError,
  SOLANA_ERROR__JSON_RPC__METHOD_NOT_FOUND,
} from "@solana/kit";
import type { Backoff } from "../backoff";
import {
  MARKET_FEED_FLOOR_RESET_RUN,
  MARKET_FEED_LINGER_MS,
  MARKET_FEED_POLL_LOCAL_MS,
  MARKET_FEED_POLL_REMOTE_MS,
  MARKET_FEED_SAFETY_NET_MS,
  MARKET_FEED_SLOT_SKEW_MAX,
  MARKET_FEED_SOCKET_FAILURES,
  MARKET_FEED_SOCKET_RETRY_MS,
  SLOT_PACE_EARLY_READS,
  SLOT_PACE_MIN_SPAN_MS,
} from "../data/timings";
import { IS_LOCALNET } from "../env";
import { clusterGate, SUBSCRIPTIONS_RPC_URL } from "../rpc";
import { createAppBackoff } from "../rpcBreaker";
import {
  type BlockTimeRpc,
  gateNowSlot,
  gateNowUnix,
  syncChainClock,
} from "./chainClock";
import { type PairMarket, routeForDirection } from "./pairMarket";

// The live market account for the market the swap page shows, from one
// `accountSubscribe`, so a visible swap tab does not poll a free endpoint for
// it. A notification carries the whole account, so the book and the active
// quote hook read the bytes held here and the slot estimate beside them; their
// only request is the chain clock's throttled, shared `getBlockTime`.
//
// Only a market something is showing has a feed: consumers retain it, and it
// closes MARKET_FEED_LINGER_MS after the last one lets go.

export type FeedStatus = "connecting" | "live" | "polling" | "paused";

export type FeedSnapshot = {
  // The account's raw bytes, null until the first read lands.
  data: Uint8Array | null;
  // The slot those bytes were read at.
  slot: number | null;
  status: FeedStatus;
};

// One read of the account: a notification, a snapshot or a poll. `data` is
// null when the account does not exist at that slot.
export type AccountUpdate = { slot: number; data: Uint8Array | null };

// Where an update came from: an HTTP read (snapshot, safety net, poll) or a
// socket notification. Each reports its own endpoint's finalized slot.
type UpdateSource = "read" | "push";

// ───────────── Slot estimate ─────────────

// The finalized slot now, without a `getSlot`: anchored on every read's
// `context.slot` and advanced between anchors at the pace observed across
// them. No fixed slot duration is assumed, so a cluster that changes its slot
// time is followed rather than mis-modeled.
//
// Until two anchors SLOT_PACE_MIN_SPAN_MS apart have been seen the pace is
// unknown and the estimate holds at the last anchor, which errs on showing a
// dying level longer, so the feed reads again at that span until it has one
// (see `learnPace`): the hold lasts about that span plus a round trip, a few
// slots past the gate margin. A pace measured over so short a span is noisy;
// each later anchor (a push, the safety-net read) re-measures it over a longer
// one. Running ahead hides a dying level early, the safe direction.
export type SlotEstimate = {
  anchor: (slot: number, atMs: number) => void;
  // The estimated slot at `nowMs`, null before the first anchor.
  at: (nowMs: number) => number | null;
  // The last anchored slot: a slot that exists, for `getBlockTime`.
  lastAnchor: () => number | null;
  // When the last anchor was taken, null before the first.
  lastAnchorAtMs: () => number | null;
  hasPace: () => boolean;
  // Forget every anchor and the pace: the feed found its floor was a bad
  // read, which would otherwise hold the estimate (and its pace) there.
  reset: () => void;
};

const MAX_ANCHORS = 8;

// How old the last anchor may be for the feed to judge an update "ahead" of
// the estimate: two safety-net windows, so a healthy live session (anchored
// at least every MARKET_FEED_SAFETY_NET_MS) qualifies and a reopened one
// after a hidden tab or a sleep does not.
const AHEAD_GUARD_MAX_GAP_MS = 2 * MARKET_FEED_SAFETY_NET_MS;

export function createSlotEstimate(): SlotEstimate {
  const anchors: { slot: number; atMs: number }[] = [];
  // Slots per millisecond, from the latest anchor and the newest one at least
  // SLOT_PACE_MIN_SPAN_MS older.
  let pace: number | null = null;

  return {
    anchor: (slot, atMs) => {
      const last = anchors.at(-1);
      // An older read anchors nothing: it would pull the estimate back.
      if (last && slot < last.slot) return;
      anchors.push({ slot, atMs });
      if (anchors.length > MAX_ANCHORS) anchors.shift();
      for (let i = anchors.length - 2; i >= 0; i--) {
        const base = anchors[i];
        if (!base || atMs - base.atMs < SLOT_PACE_MIN_SPAN_MS) continue;
        if (slot > base.slot) pace = (slot - base.slot) / (atMs - base.atMs);
        break;
      }
    },
    at: (nowMs) => {
      const last = anchors.at(-1);
      if (!last) return null;
      if (pace === null) return last.slot;
      return last.slot + Math.floor(pace * Math.max(0, nowMs - last.atMs));
    },
    lastAnchor: () => anchors.at(-1)?.slot ?? null,
    lastAnchorAtMs: () => anchors.at(-1)?.atMs ?? null,
    hasPace: () => pace !== null,
    reset: () => {
      anchors.length = 0;
      pace = null;
    },
  };
}

// ───────────── The feed ─────────────

export type FeedDeps = {
  // `getAccountInfo` at `finalized`, base64.
  read: () => Promise<AccountUpdate>;
  // `accountSubscribe` at `finalized`, base64. Rejects when the subscribe is
  // refused or the socket cannot open; the stream ends or throws on a drop.
  subscribe: (signal: AbortSignal) => Promise<AsyncIterable<AccountUpdate>>;
  // Whether a subscribe failure is the endpoint refusing the method, which
  // falls back to polling at once rather than after three failures.
  isRefusal: (e: unknown) => boolean;
  // Whether the socket may be used: the subscriptions gate. Until it opens
  // the feed polls, so a book still shows over HTTP.
  socketAllowed: () => boolean;
  onSocketAllowedChange: (listener: () => void) => () => void;
  isVisible: () => boolean;
  onVisibilityChange: (listener: () => void) => () => void;
  pollIntervalMs: number;
  // The re-subscribe curve, and the poll fallback's own failure curve.
  socketBackoff: Backoff;
  pollBackoff: Backoff;
  nowMs: () => number;
  // Called once the feed has closed with no consumers.
  onIdle: () => void;
};

export type MarketFeed = {
  // The account this feed reads, so a consumer can tell a feed for the
  // market it shows from one for the market it showed a render ago.
  market: Address;
  snapshot: () => FeedSnapshot;
  subscribe: (listener: () => void) => () => void;
  slot: SlotEstimate;
  retain: () => () => void;
};

// Abortable delay that also ends early when `wake` fires.
const delay = (
  ms: number,
  signal: AbortSignal,
  wake?: (listener: () => void) => () => void,
): Promise<void> =>
  new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const done = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      stopWake?.();
      resolve();
    };
    const timer = setTimeout(done, ms);
    signal.addEventListener("abort", done, { once: true });
    const stopWake = wake?.(done);
  });

export function createMarketFeed(market: Address, deps: FeedDeps): MarketFeed {
  let snap: FeedSnapshot = { data: null, slot: null, status: "paused" };
  const listeners = new Set<() => void>();
  const slot = createSlotEstimate();
  let refs = 0;
  let run: AbortController | null = null;
  let linger: ReturnType<typeof setTimeout> | undefined;

  const publish = (next: Partial<FeedSnapshot>) => {
    snap = { ...snap, ...next };
    for (const listener of listeners) listener();
  };
  const setStatus = (status: FeedStatus) => {
    if (snap.status !== status) publish({ status });
  };

  // A notification or read replaces the held bytes unless it is older than
  // them: each carries the whole account, so there is no diff to merge. A
  // null `data` at a slot not older is the account gone, published as such.
  //
  // One bad `context.slot` must not freeze the bytes, so the floor is
  // guarded both ways. Each guard counts its own run of suspect updates; only
  // an accepted update ends a run, and an update the other guard drops or
  // that is ignored as lag leaves it standing.
  //
  // Ahead: an update more than MARKET_FEED_SLOT_SKEW_MAX past the slot
  // estimate is dropped while the estimate has a pace and a fresh anchor
  // (AHEAD_GUARD_MAX_GAP_MS: a pace extrapolated across a hidden tab or a
  // sleep is too far off to judge by). A run of MARKET_FEED_FLOOR_RESET_RUN
  // means the estimate is what is wrong, and since a dropped update anchors
  // nothing it could never catch up, so the last of them is taken with the
  // estimate restarted.
  //
  // Older: before a pace a bad slot can land. A run of that many older
  // updates from the source that set the floor, whose finalized slot never
  // goes back, proves the floor wrong, and the newest of them replaces it
  // with the estimate restarted. An older update from the other source is
  // that endpoint lagging, however far, and counts for nothing: the fresher
  // endpoint keeps the floor, as it always has.
  let floorSource: UpdateSource | null = null;
  let aheadRun = 0;
  let olderRun: { count: number; newest: AccountUpdate } | null = null;
  const accept = (update: AccountUpdate, source: UpdateSource) => {
    aheadRun = 0;
    olderRun = null;
    floorSource = source;
    slot.anchor(update.slot, deps.nowMs());
    publish({ slot: update.slot, data: update.data });
  };
  const apply = (update: AccountUpdate, source: UpdateSource) => {
    const nowMs = deps.nowMs();
    const anchoredAt = slot.lastAnchorAtMs();
    const fresh =
      anchoredAt !== null && nowMs - anchoredAt <= AHEAD_GUARD_MAX_GAP_MS;
    const nowSlot = slot.hasPace() && fresh ? slot.at(nowMs) : null;
    if (nowSlot !== null && update.slot > nowSlot + MARKET_FEED_SLOT_SKEW_MAX) {
      aheadRun += 1;
      if (aheadRun < MARKET_FEED_FLOOR_RESET_RUN) return;
      slot.reset();
      accept(update, source);
      return;
    }
    if (snap.slot === null || update.slot >= snap.slot) {
      accept(update, source);
      return;
    }
    if (source !== floorSource) return;
    const run = olderRun;
    olderRun =
      run && run.newest.slot > update.slot
        ? { ...run, count: run.count + 1 }
        : { count: (run?.count ?? 0) + 1, newest: update };
    if (olderRun.count < MARKET_FEED_FLOOR_RESET_RUN) return;
    slot.reset();
    accept(olderRun.newest, source);
  };

  const readOnce = async (signal: AbortSignal): Promise<boolean> => {
    try {
      const update = await deps.read();
      if (!signal.aborted) apply(update, "read");
      return true;
    } catch {
      return false;
    }
  };

  // Read again every SLOT_PACE_MIN_SPAN_MS, a few times at most, until the
  // slot estimate has a pace: one extra read is not enough when it fails or
  // lands on the snapshot's slot. Paid once per feed, not per reconnect.
  const learnPace = async (signal: AbortSignal) => {
    for (let i = 0; i < SLOT_PACE_EARLY_READS && !slot.hasPace(); i++) {
      await delay(SLOT_PACE_MIN_SPAN_MS, signal);
      if (signal.aborted || slot.hasPace()) return;
      await readOnce(signal);
    }
  };

  // One socket session: subscribe, then snapshot (a subscription reports only
  // changes), then hold the stream with a safety-net read every
  // MARKET_FEED_SAFETY_NET_MS. Resolves with why it ended.
  //
  // A session counts as healthy, resetting the failure count and the curve,
  // only once it has held for a whole safety-net window. Not on a
  // notification: a socket that delivers one and drops would reset every
  // cycle and re-subscribe, snapshot included, at the curve's base forever.
  const socketSession = async (
    signal: AbortSignal,
    onHealthy: () => void,
  ): Promise<"refused" | "failed"> => {
    const session = new AbortController();
    const end = () => session.abort();
    signal.addEventListener("abort", end, { once: true });
    let safetyNet: ReturnType<typeof setInterval> | undefined;
    try {
      let stream: AsyncIterable<AccountUpdate>;
      try {
        stream = await deps.subscribe(session.signal);
      } catch (e) {
        return deps.isRefusal(e) ? "refused" : "failed";
      }
      if (signal.aborted) return "failed";
      setStatus("live");
      // Ask for the first notification before the snapshot, so one that
      // lands during the snapshot's round trip is held for us, not lost. Its
      // rejection, if the socket drops meanwhile, is taken below.
      const notifications = stream[Symbol.asyncIterator]();
      let next = notifications.next();
      next.catch(() => {});
      // A failed snapshot is not a socket failure: the safety net retries it.
      await readOnce(signal);
      void learnPace(session.signal);
      let held = false;
      safetyNet = setInterval(() => {
        if (!held) {
          held = true;
          onHealthy();
        }
        void readOnce(signal);
      }, MARKET_FEED_SAFETY_NET_MS);
      while (!signal.aborted) {
        const result = await next;
        if (result.done || signal.aborted) break;
        apply(result.value, "push");
        next = notifications.next();
        next.catch(() => {});
      }
      return "failed";
    } catch {
      return "failed";
    } finally {
      if (safetyNet !== undefined) clearInterval(safetyNet);
      signal.removeEventListener("abort", end);
      session.abort();
    }
  };

  // Fires only when the gate change opened the socket: the gate also
  // notifies on its other transitions, which must not cut a poll wait short.
  const gateOpened = (listener: () => void) =>
    deps.onSocketAllowedChange(() => {
      if (deps.socketAllowed()) listener();
    });

  const loop = async (signal: AbortSignal) => {
    let failures = 0;
    let pollUntil = 0;
    const healthy = () => {
      failures = 0;
      deps.socketBackoff.reset();
    };
    while (!signal.aborted) {
      if (!deps.socketAllowed() || deps.nowMs() < pollUntil) {
        setStatus("polling");
        // Reads are the only source now, so they own the floor: an older one
        // counts toward its reset, or a floor a push set would hold for good.
        floorSource = "read";
        const ok = await readOnce(signal);
        if (ok) deps.pollBackoff.reset();
        const wait = ok ? deps.pollIntervalMs : deps.pollBackoff.fail();
        const untilSocket = pollUntil - deps.nowMs();
        // The socket's retry time, or the gate opening, ends the wait early.
        await delay(
          untilSocket > 0 ? Math.min(wait, untilSocket) : wait,
          signal,
          deps.socketAllowed() ? undefined : gateOpened,
        );
        continue;
      }
      setStatus("connecting");
      const outcome = await socketSession(signal, healthy);
      if (signal.aborted) return;
      if (outcome === "refused") {
        pollUntil = deps.nowMs() + MARKET_FEED_SOCKET_RETRY_MS;
        continue;
      }
      // No longer live while it waits to re-subscribe.
      setStatus("connecting");
      failures += 1;
      if (failures >= MARKET_FEED_SOCKET_FAILURES) {
        failures = 0;
        deps.socketBackoff.reset();
        pollUntil = deps.nowMs() + MARKET_FEED_SOCKET_RETRY_MS;
        continue;
      }
      await delay(deps.socketBackoff.fail(), signal);
    }
  };

  const start = () => {
    if (run) return;
    run = new AbortController();
    void loop(run.signal);
  };
  const stop = () => {
    run?.abort();
    run = null;
    setStatus("paused");
  };

  // Open while retained in a visible tab; otherwise close after the linger,
  // and on a close with no consumers, leave the registry.
  const reconcile = () => {
    const wanted = refs > 0 && deps.isVisible();
    if (wanted) {
      if (linger !== undefined) clearTimeout(linger);
      linger = undefined;
      start();
      return;
    }
    if (linger !== undefined) return;
    linger = setTimeout(() => {
      linger = undefined;
      stop();
      if (refs === 0) {
        unwatch();
        deps.onIdle();
      }
    }, MARKET_FEED_LINGER_MS);
  };
  const unwatch = deps.onVisibilityChange(reconcile);

  return {
    market,
    snapshot: () => snap,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    slot,
    retain: () => {
      refs += 1;
      reconcile();
      let released = false;
      return () => {
        if (released) return;
        released = true;
        refs -= 1;
        reconcile();
      };
    },
  };
}

// ───────────── The registry ─────────────

type Runtime = Pick<SolanaClientRuntime, "rpc" | "rpcSubscriptions">;

const feeds = new Map<Address, MarketFeed>();

const base64 = getBase64Encoder();
const bytesOf = (
  value: { data: readonly [string, string] } | null,
): Uint8Array | null =>
  value ? new Uint8Array(base64.encode(value.data[0])) : null;

const ACCOUNT_CONFIG = {
  commitment: "finalized",
  encoding: "base64",
} as const;

const POLL_MS = IS_LOCALNET
  ? MARKET_FEED_POLL_LOCAL_MS
  : MARKET_FEED_POLL_REMOTE_MS;

const runtimeDeps = (
  runtime: Runtime,
  market: Address,
): Omit<FeedDeps, "onIdle"> => ({
  read: async () => {
    const { context, value } = await runtime.rpc
      .getAccountInfo(market, ACCOUNT_CONFIG)
      .send();
    return { slot: Number(context.slot), data: bytesOf(value) };
  },
  subscribe: async (signal) => {
    const notifications = await runtime.rpcSubscriptions
      .accountNotifications(market, ACCOUNT_CONFIG)
      .subscribe({ abortSignal: signal });
    return (async function* () {
      for await (const { context, value } of notifications) {
        yield { slot: Number(context.slot), data: bytesOf(value) };
      }
    })();
  },
  isRefusal: (e) => isSolanaError(e, SOLANA_ERROR__JSON_RPC__METHOD_NOT_FOUND),
  socketAllowed: () => clusterGate.verified(SUBSCRIPTIONS_RPC_URL),
  onSocketAllowedChange: (listener) => clusterGate.subscribe(listener),
  isVisible: () => document.visibilityState === "visible",
  onVisibilityChange: (listener) => {
    document.addEventListener("visibilitychange", listener);
    return () => document.removeEventListener("visibilitychange", listener);
  },
  pollIntervalMs: POLL_MS,
  socketBackoff: createAppBackoff(),
  pollBackoff: createAppBackoff(POLL_MS),
  nowMs: () => Date.now(),
});

// The feed for `market`, created on first use. The first consumer's runtime
// serves it; the app has one.
export function marketFeedFor(runtime: Runtime, market: Address): MarketFeed {
  let feed = feeds.get(market);
  if (!feed) {
    feed = createMarketFeed(market, {
      ...runtimeDeps(runtime, market),
      onIdle: () => feeds.delete(market),
    });
    feeds.set(market, feed);
  }
  return feed;
}

// Both halves of the expiry gate from the feed, with no `getSlot`: the slot
// estimate, margined, and the wall clock, chain-checked against the last
// anchored slot (its `getBlockTime` throttled and shared, as for every
// consumer). Null until the feed has read the account once.
export async function feedGateClocks(
  rpc: BlockTimeRpc,
  feed: MarketFeed,
  nowMs: number = Date.now(),
): Promise<{
  nowSlot: ReturnType<typeof gateNowSlot>;
  nowUnix: ReturnType<typeof gateNowUnix>;
} | null> {
  const anchor = feed.slot.lastAnchor();
  const estimate = feed.slot.at(nowMs);
  if (anchor === null || estimate === null) return null;
  await syncChainClock(rpc, anchor);
  return { nowSlot: gateNowSlot(estimate), nowUnix: gateNowUnix() };
}

// A quote's eCLOB leg from the feed: the route for `inputMint`'s direction,
// priced off the held bytes, with both clocks. Everything a quote tick needs,
// so it sends no request beyond the clock's throttled `getBlockTime`. Null
// until the feed has read the account.
export async function feedGatedLeg(
  rpc: BlockTimeRpc,
  pair: PairMarket,
  feed: MarketFeed,
  inputMint: string,
): Promise<{
  leg: { route: EclobRoute };
  nowSlot: number;
  nowUnix: number;
} | null> {
  const { data } = feed.snapshot();
  if (!data) return null;
  const clocks = await feedGateClocks(rpc, feed);
  if (!clocks) return null;
  return {
    leg: { route: routeForDirection(pair, inputMint, data) },
    ...clocks,
  };
}
