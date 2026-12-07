import { getMarketHeaderSize } from "@dropset/sdk";
import { type Address, address } from "@solana/kit";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createBackoff } from "../backoff";
import {
  MARKET_FEED_LINGER_MS,
  MARKET_FEED_SAFETY_NET_MS,
  MARKET_FEED_SOCKET_RETRY_MS,
  SLOT_SAFETY_MARGIN_SLOTS,
} from "../data/timings";
import {
  type AccountUpdate,
  createMarketFeed,
  createSlotEstimate,
  type FeedDeps,
  feedGateClocks,
  feedGatedLeg,
  type MarketFeed,
} from "./marketFeed";
import type { PairMarket } from "./pairMarket";

const MARKET = address("11111111111111111111111111111112");
const POLL_MS = 3_000;

const bytes = (tag: number): Uint8Array => new Uint8Array([tag]);

// A subscription the test drives: push a notification, drop the socket.
function controlledStream() {
  const queue: AccountUpdate[] = [];
  let wake: (() => void) | null = null;
  let ended: "ok" | Error | null = null;
  const kick = () => {
    wake?.();
    wake = null;
  };
  const iterable: AsyncIterable<AccountUpdate> = {
    async *[Symbol.asyncIterator]() {
      while (true) {
        const next = queue.shift();
        if (next) {
          yield next;
          continue;
        }
        if (ended === "ok") return;
        if (ended) throw ended;
        await new Promise<void>((r) => {
          wake = r;
        });
      }
    },
  };
  return {
    iterable,
    push: (u: AccountUpdate) => {
      queue.push(u);
      kick();
    },
    drop: () => {
      ended = new Error("socket closed");
      kick();
    },
  };
}

type Harness = {
  feed: MarketFeed;
  deps: FeedDeps;
  streams: ReturnType<typeof controlledStream>[];
  reads: AccountUpdate[];
  setVisible: (v: boolean) => void;
  onIdle: ReturnType<typeof vi.fn>;
};

function harness(
  opts: { subscribe?: FeedDeps["subscribe"]; refusal?: boolean } = {},
): Harness {
  const streams: ReturnType<typeof controlledStream>[] = [];
  const reads: AccountUpdate[] = [];
  let visible = true;
  const visibilityListeners = new Set<() => void>();
  const onIdle = vi.fn();
  let readSlot = 100;
  const deps: FeedDeps = {
    read: vi.fn(async () => {
      const u = reads.shift() ?? { slot: readSlot, data: bytes(readSlot) };
      readSlot += 1;
      return u;
    }),
    subscribe:
      opts.subscribe ??
      vi.fn(async (signal: AbortSignal) => {
        const s = controlledStream();
        signal.addEventListener("abort", s.drop);
        streams.push(s);
        return s.iterable;
      }),
    isRefusal: () => opts.refusal ?? false,
    socketAllowed: () => true,
    onSocketAllowedChange: () => () => {},
    isVisible: () => visible,
    onVisibilityChange: (l) => {
      visibilityListeners.add(l);
      return () => visibilityListeners.delete(l);
    },
    pollIntervalMs: POLL_MS,
    socketBackoff: createBackoff({ baseMs: 2_000, capMs: 60_000 }, () => 1),
    pollBackoff: createBackoff({ baseMs: POLL_MS, capMs: 60_000 }, () => 1),
    nowMs: () => Date.now(),
    onIdle,
  };
  return {
    feed: createMarketFeed(MARKET, deps),
    deps,
    streams,
    reads,
    setVisible: (v) => {
      visible = v;
      for (const l of visibilityListeners) l();
    },
    onIdle,
  };
}

const settle = () => vi.advanceTimersByTimeAsync(0);

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("market feed", () => {
  it("subscribes, then takes a snapshot, and goes live", async () => {
    const h = harness();
    h.feed.retain();
    await settle();
    expect(h.deps.subscribe).toHaveBeenCalledTimes(1);
    expect(h.deps.read).toHaveBeenCalledTimes(1);
    const order = [
      vi.mocked(h.deps.subscribe).mock.invocationCallOrder[0],
      vi.mocked(h.deps.read).mock.invocationCallOrder[0],
    ];
    expect(order[0]).toBeLessThan(order[1] ?? 0);
    expect(h.feed.snapshot()).toMatchObject({ status: "live", slot: 100 });
  });

  it("drops a snapshot older than the bytes it holds", async () => {
    const h = harness();
    h.reads.push({ slot: 90, data: bytes(90) });
    let release: (() => void) | undefined;
    // Hold the snapshot until a notification has landed first.
    const read = h.deps.read;
    let gate: (() => void) | undefined;
    h.deps.read = vi.fn(async () => {
      await new Promise<void>((r) => {
        gate = r;
      });
      return read();
    });
    const feed = createMarketFeed(MARKET, h.deps);
    release = feed.retain();
    await settle();
    h.streams[0]?.push({ slot: 95, data: bytes(95) });
    await settle();
    gate?.();
    await settle();
    expect(feed.snapshot()).toMatchObject({ slot: 95, data: bytes(95) });
    release();
  });

  it("replaces the bytes with each newer notification", async () => {
    const h = harness();
    h.feed.retain();
    await settle();
    h.streams[0]?.push({ slot: 120, data: bytes(7) });
    await settle();
    expect(h.feed.snapshot()).toMatchObject({ slot: 120, data: bytes(7) });
  });

  it("repairs a lost notification with the safety-net read", async () => {
    const h = harness();
    h.feed.retain();
    await settle();
    expect(h.deps.read).toHaveBeenCalledTimes(1);
    // The snapshot, one early read that teaches the pace, then the net.
    await vi.advanceTimersByTimeAsync(MARKET_FEED_SAFETY_NET_MS);
    expect(h.deps.read).toHaveBeenCalledTimes(3);
    expect(h.feed.snapshot().slot).toBe(102);
  });

  it("anchors the slot estimate on its own reads and pushes", async () => {
    const h = harness();
    h.feed.retain();
    await settle(); // snapshot at slot 100
    await vi.advanceTimersByTimeAsync(10_000);
    h.streams[0]?.push({ slot: 125, data: bytes(1) });
    await settle();
    // The pace is measured from the newest anchor at least 2 s older: the
    // early read at 2 s, slot 101. 24 slots over 8 s, then 4 s more.
    expect(h.feed.slot.at(Date.now() + 4_000)).toBe(137);
  });

  it("learns the pace within seconds when an early read finds no new slot", async () => {
    const h = harness();
    h.reads.push({ slot: 100, data: bytes(100) }, { slot: 100, data: null });
    h.feed.retain();
    await settle();
    await vi.advanceTimersByTimeAsync(2_000);
    expect(h.feed.slot.hasPace()).toBe(false);
    await vi.advanceTimersByTimeAsync(2_000);
    expect(h.feed.slot.hasPace()).toBe(true);
    expect(h.deps.read).toHaveBeenCalledTimes(3);
  });

  it("falls back after three sessions that drop right after a push", async () => {
    const h = harness();
    h.feed.retain();
    for (const wait of [0, 2_000, 4_000]) {
      await vi.advanceTimersByTimeAsync(wait);
      const stream = h.streams.at(-1);
      stream?.push({ slot: 200 + wait, data: bytes(2) });
      await settle();
      stream?.drop();
      await settle();
    }
    expect(h.feed.snapshot().status).toBe("polling");
  });

  it("counts a session that held a safety-net window as healthy", async () => {
    const h = harness();
    h.feed.retain();
    await settle();
    h.streams.at(-1)?.drop();
    await vi.advanceTimersByTimeAsync(2_000);
    h.streams.at(-1)?.drop();
    await vi.advanceTimersByTimeAsync(4_000);
    // The third session holds past the net, so its drop starts over.
    await vi.advanceTimersByTimeAsync(MARKET_FEED_SAFETY_NET_MS);
    h.streams.at(-1)?.drop();
    await settle();
    expect(h.feed.snapshot().status).toBe("connecting");
    // Back at the curve's base: 2 s, not 8 s.
    await vi.advanceTimersByTimeAsync(2_000);
    expect(h.deps.subscribe).toHaveBeenCalledTimes(4);
  });

  it("takes a new snapshot on reconnect, after the backoff", async () => {
    const h = harness();
    h.feed.retain();
    await settle();
    h.streams[0]?.drop();
    await settle();
    expect(h.feed.snapshot().status).toBe("connecting");
    await vi.advanceTimersByTimeAsync(1_999);
    expect(h.deps.subscribe).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(h.deps.subscribe).toHaveBeenCalledTimes(2);
    expect(h.deps.read).toHaveBeenCalledTimes(2);
    expect(h.feed.snapshot().status).toBe("live");
  });

  it("counts consumers and lingers before closing", async () => {
    const h = harness();
    const a = h.feed.retain();
    const b = h.feed.retain();
    await settle();
    a();
    await vi.advanceTimersByTimeAsync(MARKET_FEED_LINGER_MS);
    expect(h.feed.snapshot().status).toBe("live");
    b();
    await vi.advanceTimersByTimeAsync(MARKET_FEED_LINGER_MS - 1);
    expect(h.feed.snapshot().status).toBe("live");
    // A return inside the linger keeps the socket and the bytes.
    const c = h.feed.retain();
    await vi.advanceTimersByTimeAsync(MARKET_FEED_LINGER_MS);
    expect(h.feed.snapshot().status).toBe("live");
    expect(h.deps.subscribe).toHaveBeenCalledTimes(1);
    c();
    await vi.advanceTimersByTimeAsync(MARKET_FEED_LINGER_MS);
    expect(h.feed.snapshot().status).toBe("paused");
    expect(h.onIdle).toHaveBeenCalledTimes(1);
  });

  it("pauses in a hidden tab and resumes with a snapshot", async () => {
    const h = harness();
    h.feed.retain();
    await settle();
    h.setVisible(false);
    await vi.advanceTimersByTimeAsync(MARKET_FEED_LINGER_MS);
    expect(h.feed.snapshot().status).toBe("paused");
    expect(h.onIdle).not.toHaveBeenCalled();
    const reads = vi.mocked(h.deps.read).mock.calls.length;
    await vi.advanceTimersByTimeAsync(MARKET_FEED_SAFETY_NET_MS * 4);
    expect(vi.mocked(h.deps.read).mock.calls.length).toBe(reads);
    h.setVisible(true);
    await settle();
    expect(h.deps.subscribe).toHaveBeenCalledTimes(2);
    expect(vi.mocked(h.deps.read).mock.calls.length).toBe(reads + 1);
    expect(h.feed.snapshot().status).toBe("live");
  });

  it("falls back to polling after three socket failures", async () => {
    const subscribe = vi.fn(async () => {
      throw new Error("socket refused to open");
    });
    const h = harness({ subscribe });
    h.feed.retain();
    await settle();
    // Failures one and two wait 2 s and 4 s on the curve; the third polls.
    await vi.advanceTimersByTimeAsync(6_000);
    expect(subscribe).toHaveBeenCalledTimes(3);
    expect(h.feed.snapshot().status).toBe("polling");
    const reads = vi.mocked(h.deps.read).mock.calls.length;
    await vi.advanceTimersByTimeAsync(POLL_MS * 3);
    expect(vi.mocked(h.deps.read).mock.calls.length).toBe(reads + 3);
    // The socket is tried again once the retry window, opened at 6 s, ends.
    await vi.advanceTimersByTimeAsync(MARKET_FEED_SOCKET_RETRY_MS - 9_001);
    expect(subscribe).toHaveBeenCalledTimes(3);
    await vi.advanceTimersByTimeAsync(1);
    expect(subscribe).toHaveBeenCalledTimes(4);
  });

  it("polls until the subscriptions gate opens, then subscribes", async () => {
    const h = harness();
    let allowed = false;
    const gateListeners = new Set<() => void>();
    h.deps.socketAllowed = () => allowed;
    h.deps.onSocketAllowedChange = (l) => {
      gateListeners.add(l);
      return () => gateListeners.delete(l);
    };
    const feed = createMarketFeed(MARKET, h.deps);
    feed.retain();
    await settle();
    expect(feed.snapshot().status).toBe("polling");
    // A gate change that leaves it closed does not cut the wait short.
    for (const l of gateListeners) l();
    await settle();
    expect(h.deps.read).toHaveBeenCalledTimes(1);
    allowed = true;
    for (const l of gateListeners) l();
    await settle();
    expect(h.deps.subscribe).toHaveBeenCalledTimes(1);
    expect(feed.snapshot().status).toBe("live");
  });

  it("polls at once when the subscribe is refused", async () => {
    const subscribe = vi.fn(async () => {
      throw new Error("Method not found");
    });
    const h = harness({ subscribe, refusal: true });
    h.feed.retain();
    await settle();
    expect(subscribe).toHaveBeenCalledTimes(1);
    expect(h.feed.snapshot()).toMatchObject({ status: "polling", slot: 100 });
  });

  it("publishes a deleted account as no data", async () => {
    const h = harness();
    h.feed.retain();
    await settle(); // snapshot at slot 100, with bytes
    h.streams[0]?.push({ slot: 101, data: null });
    await settle();
    expect(h.feed.snapshot()).toMatchObject({ slot: 101, data: null });
  });
});

describe("slot floor", () => {
  it("resets a floor an inflated push set once that source goes back", async () => {
    const h = harness();
    h.feed.retain();
    await settle(); // snapshot at slot 100
    const stream = h.streams[0];
    stream?.push({ slot: 10_000, data: bytes(1) });
    await settle();
    stream?.push({ slot: 101, data: bytes(101) });
    await settle();
    // One older push is routine; the floor holds.
    expect(h.feed.snapshot()).toMatchObject({ slot: 10_000, data: bytes(1) });
    stream?.push({ slot: 103, data: bytes(103) });
    stream?.push({ slot: 102, data: bytes(102) });
    await settle();
    // The third resets it, to the newest of the run, and restarts the estimate.
    expect(h.feed.snapshot()).toMatchObject({ slot: 103, data: bytes(103) });
    expect(h.feed.slot.lastAnchor()).toBe(103);
    stream?.push({ slot: 104, data: bytes(104) });
    await settle();
    expect(h.feed.snapshot().slot).toBe(104);
  });

  it("resets a floor an inflated read set once reads go back", async () => {
    const h = harness();
    h.reads.push({ slot: 10_000, data: bytes(1) });
    h.feed.retain();
    await settle(); // the snapshot reads the inflated slot
    // No pace yet, so the early reads at 2, 4 and 6 s find slots 101 to 103.
    await vi.advanceTimersByTimeAsync(4_000);
    expect(h.feed.snapshot().slot).toBe(10_000);
    await vi.advanceTimersByTimeAsync(2_000);
    expect(h.feed.snapshot()).toMatchObject({ slot: 103, data: bytes(103) });
  });

  it("never hands the floor to a reader lagging far behind the socket", async () => {
    const h = harness();
    h.feed.retain();
    await settle(); // snapshot at slot 100
    h.streams[0]?.push({ slot: 400, data: bytes(4) });
    await settle();
    // The early reads and the first safety net find 101 to 104: 300 slots
    // behind, but another source's lag, so they count for nothing.
    await vi.advanceTimersByTimeAsync(MARKET_FEED_SAFETY_NET_MS);
    expect(h.deps.read).toHaveBeenCalledTimes(5);
    expect(h.feed.snapshot()).toMatchObject({ slot: 400, data: bytes(4) });
    h.streams[0]?.push({ slot: 401, data: bytes(5) });
    await settle();
    expect(h.feed.snapshot()).toMatchObject({ slot: 401, data: bytes(5) });
  });

  it("counts polls toward the reset once the socket falls back", async () => {
    const h = harness();
    h.feed.retain();
    await settle(); // snapshot at slot 100
    h.streams[0]?.push({ slot: 10_000, data: bytes(1) });
    await settle();
    // Three sessions drop, so the feed falls back to polling.
    for (const wait of [0, 2_000, 4_000]) {
      await vi.advanceTimersByTimeAsync(wait);
      h.streams.at(-1)?.drop();
      await settle();
    }
    expect(h.feed.snapshot()).toMatchObject({
      status: "polling",
      slot: 10_000,
    });
    await vi.advanceTimersByTimeAsync(POLL_MS * 3);
    expect(h.feed.snapshot().slot).toBeLessThan(10_000);
  });

  it("takes the snapshot after a long hidden gap the old pace misjudges", async () => {
    const h = harness();
    h.feed.retain();
    await settle(); // snapshot at slot 100
    await vi.advanceTimersByTimeAsync(2_000); // 101: one slot per 2 s
    h.setVisible(false);
    await vi.advanceTimersByTimeAsync(30 * 60_000);
    // The chain ran faster than that pace: past the estimate by far more
    // than the skew, but the anchor is too old to judge by.
    h.reads.push({ slot: 3_000, data: bytes(3) });
    h.setVisible(true);
    await settle();
    expect(h.feed.snapshot()).toMatchObject({ slot: 3_000, data: bytes(3) });
  });

  it("ignores reads a few slots behind a push", async () => {
    const h = harness();
    h.feed.retain();
    await settle();
    h.streams[0]?.push({ slot: 200, data: bytes(2) });
    await settle();
    await vi.advanceTimersByTimeAsync(6_000);
    expect(h.deps.read).toHaveBeenCalledTimes(4);
    expect(h.feed.snapshot()).toMatchObject({ slot: 200, data: bytes(2) });
  });

  it("drops an update far past the slot estimate once it has a pace", async () => {
    const h = harness();
    h.feed.retain();
    await settle(); // snapshot at slot 100
    await vi.advanceTimersByTimeAsync(2_000); // early read at 101: a pace
    expect(h.feed.slot.hasPace()).toBe(true);
    h.streams[0]?.push({ slot: 10_000, data: bytes(1) });
    await settle();
    expect(h.feed.snapshot().slot).toBe(101);
    h.streams[0]?.push({ slot: 102, data: bytes(102) });
    await settle();
    expect(h.feed.snapshot()).toMatchObject({ slot: 102, data: bytes(102) });
  });

  it("follows the chain when the estimate itself has fallen behind", async () => {
    const h = harness();
    h.feed.retain();
    await settle(); // snapshot at slot 100
    await vi.advanceTimersByTimeAsync(2_000); // early read at 101: a pace
    const stream = h.streams[0];
    stream?.push({ slot: 5_000, data: bytes(1) });
    stream?.push({ slot: 5_001, data: bytes(2) });
    await settle();
    expect(h.feed.snapshot().slot).toBe(101);
    stream?.push({ slot: 5_002, data: bytes(3) });
    await settle();
    // The third in a row is the chain, not a bad read.
    expect(h.feed.snapshot()).toMatchObject({ slot: 5_002, data: bytes(3) });
    expect(h.feed.slot.lastAnchor()).toBe(5_002);
  });
});

describe("slot estimate", () => {
  it("holds at the anchor until a pace is observed", () => {
    const s = createSlotEstimate();
    expect(s.at(0)).toBeNull();
    s.anchor(1_000, 0);
    expect(s.at(10_000)).toBe(1_000);
  });

  it("advances at the observed pace between anchors", () => {
    const s = createSlotEstimate();
    s.anchor(1_000, 0);
    // 25 slots over 10 s: 400 ms slots, learned rather than assumed.
    s.anchor(1_025, 10_000);
    expect(s.at(10_000)).toBe(1_025);
    expect(s.at(14_000)).toBe(1_035);
  });

  it("ignores an anchor too close to the last for a pace reading", () => {
    const s = createSlotEstimate();
    s.anchor(1_000, 0);
    s.anchor(1_000, 100);
    expect(s.at(5_000)).toBe(1_000);
  });

  it("does not anchor on an older slot", () => {
    const s = createSlotEstimate();
    s.anchor(1_000, 0);
    s.anchor(990, 5_000);
    expect(s.lastAnchor()).toBe(1_000);
  });

  it("forgets its anchors and pace on a reset", () => {
    const s = createSlotEstimate();
    s.anchor(1_000, 0);
    s.anchor(1_025, 10_000);
    s.reset();
    expect(s.at(10_000)).toBeNull();
    expect(s.hasPace()).toBe(false);
    s.anchor(990, 12_000);
    expect(s.lastAnchor()).toBe(990);
  });
});

// Counts every call the code under test makes on the RPC.
function countingRpc() {
  const calls: string[] = [];
  const rpc = {
    getBlockTime: (slot: bigint) => {
      calls.push("getBlockTime");
      return {
        send: async () => BigInt(Math.floor(Date.now() / 1000)) + 0n * slot,
      };
    },
  };
  return { rpc, calls };
}

function liveFeed(): { feed: MarketFeed; push: (u: AccountUpdate) => void } {
  const h = harness();
  h.feed.retain();
  return {
    feed: h.feed,
    push: (u) => h.streams[0]?.push(u),
  };
}

describe("expiry between pushes", () => {
  it("expires a level on a quiet market with no network call", async () => {
    vi.setSystemTime(1_800_000_000_000);
    const { rpc, calls } = countingRpc();
    const { feed } = liveFeed();
    await settle();
    // Two anchors 10 s apart teach the pace: 25 slots, 400 ms each.
    feed.slot.anchor(1_000, Date.now());
    vi.setSystemTime(Date.now() + 10_000);
    feed.slot.anchor(1_025, Date.now());
    await feedGateClocks(rpc, feed); // the one throttled clock sync
    const synced = calls.length;

    // A level whose slot deadline is 20 slots ahead of the gate.
    const deadline = 1_025 + SLOT_SAFETY_MARGIN_SLOTS + 20;
    const before = await feedGateClocks(rpc, feed);
    expect(before?.nowSlot).toBeLessThan(deadline);
    vi.setSystemTime(Date.now() + 8_000);
    const after = await feedGateClocks(rpc, feed);
    expect(after?.nowSlot).toBeGreaterThanOrEqual(deadline);
    expect(calls.length).toBe(synced);
  });
});

describe("quote tick", () => {
  it("builds the leg from the feed and sends no RPC", async () => {
    const { rpc, calls } = countingRpc();
    const { feed, push } = liveFeed();
    await settle();
    const data = new Uint8Array(getMarketHeaderSize() + 64);
    push({ slot: 500, data });
    await settle();
    await feedGateClocks(rpc, feed);
    const synced = calls.length;

    const base = address("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v");
    const quote = address("Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB");
    const program = address("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA");
    const pair: PairMarket = {
      programAddress: program,
      market: MARKET as Address,
      baseMint: base,
      quoteMint: quote,
      baseTokenProgram: program,
      quoteTokenProgram: program,
      baseDisplayMint: base,
    };
    const sell = await feedGatedLeg(rpc, pair, feed, base);
    const buy = await feedGatedLeg(rpc, pair, feed, quote);
    expect(sell?.leg.route).toMatchObject({ side: "sell", outputMint: quote });
    expect(buy?.leg.route).toMatchObject({ side: "buy", outputMint: base });
    expect(sell?.leg.route.marketData).toBe(data);
    // A slot is supplied, so the SDK's quote reads no `getSlot` either.
    expect(sell?.nowSlot).toBe(500 + SLOT_SAFETY_MARGIN_SLOTS);
    expect(calls.length).toBe(synced);
  });
});
