import { quoteBestRoute, quoteEclob } from "@dropset/sdk";
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  MARKET_FEED_WAIT_MS,
  QUOTE_DEBOUNCE_MS,
  QUOTE_REFRESH_MS,
} from "../data/timings";
import { feedGatedLeg } from "../eclob/marketFeed";
import { useEclobQuote } from "./useEclobQuote";
import { useRouterQuote } from "./useRouterQuote";

// Both quote hooks wait on the market feed's first read: until it lands, a
// tick reschedules after MARKET_FEED_WAIT_MS rather than the refresh
// interval, and prices nothing. The real poll chain runs under fake timers,
// so these tests read the schedule it keeps, not a return value.

// One client, pair and feed for the test's life: all three are effect
// dependencies, so a fresh object per render would restart the chain every
// render.
const { client, feed, pair } = vi.hoisted(() => ({
  client: { runtime: { rpc: {} } },
  feed: { market: "market" },
  pair: { market: "market" },
}));
vi.mock("@solana/react-hooks", () => ({ useSolanaClient: () => client }));
vi.mock("./usePairMarket", () => ({ usePairMarket: () => pair }));
vi.mock("./useMarketFeed", () => ({ useRetainedFeed: () => feed }));
vi.mock("../eclob/marketFeed", () => ({ feedGatedLeg: vi.fn() }));
vi.mock("@dropset/sdk", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@dropset/sdk")>()),
  quoteBestRoute: vi.fn(),
  quoteEclob: vi.fn(),
}));

const IN_MINT = "in-mint";
const OUT_MINT = "out-mint";
const AMOUNT = 1_000_000n;
const GATED = { leg: { route: {} }, nowSlot: 1, nowUnix: 1 };

// Advance the fake clock inside act, so the ticks' state updates flush.
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  vi.useFakeTimers();
  vi.mocked(feedGatedLeg).mockReset().mockResolvedValue(null);
  vi.mocked(quoteEclob)
    .mockReset()
    .mockResolvedValue({
      inAmount: AMOUNT,
      outAmount: 5n,
      platformFeeBps: 0,
      venue: "dropset",
    } as Awaited<ReturnType<typeof quoteEclob>>);
  vi.mocked(quoteBestRoute)
    .mockReset()
    .mockResolvedValue({
      aggregator: { cause: null },
      best: {
        inAmount: AMOUNT,
        outAmount: 5n,
        platformFeeBps: 0,
        venue: "dropset",
      },
    } as unknown as Awaited<ReturnType<typeof quoteBestRoute>>);
});

afterEach(() => {
  vi.useRealTimers();
});

// The first tick fires after the debounce; while the feed is unread each
// later tick follows MARKET_FEED_WAIT_MS after it, well inside the refresh
// interval, and once the feed reads the next tick prices.
const expectFeedWait = async (priced: () => number) => {
  await advance(QUOTE_DEBOUNCE_MS);
  expect(feedGatedLeg).toHaveBeenCalledTimes(1);
  expect(priced()).toBe(0);

  await advance(MARKET_FEED_WAIT_MS - 1);
  expect(feedGatedLeg).toHaveBeenCalledTimes(1);
  await advance(1);
  expect(feedGatedLeg).toHaveBeenCalledTimes(2);
  expect(priced()).toBe(0);

  vi.mocked(feedGatedLeg).mockResolvedValue(
    GATED as Awaited<ReturnType<typeof feedGatedLeg>>,
  );
  await advance(MARKET_FEED_WAIT_MS);
  expect(feedGatedLeg).toHaveBeenCalledTimes(3);
  expect(priced()).toBe(1);
};

describe("useEclobQuote", () => {
  it("waits MARKET_FEED_WAIT_MS for the feed's first read", async () => {
    expect(MARKET_FEED_WAIT_MS).toBeLessThan(QUOTE_REFRESH_MS);
    const { result } = renderHook(() =>
      useEclobQuote(IN_MINT, OUT_MINT, 6, "1", true),
    );
    await expectFeedWait(() => vi.mocked(quoteEclob).mock.calls.length);
    expect(result.current.status).toBe("ok");
  });
});

describe("useRouterQuote", () => {
  it("waits MARKET_FEED_WAIT_MS for the feed's first read", async () => {
    const { result } = renderHook(() =>
      useRouterQuote(IN_MINT, OUT_MINT, 6, "1", true, true),
    );
    await expectFeedWait(() => vi.mocked(quoteBestRoute).mock.calls.length);
    expect(quoteBestRoute).toHaveBeenCalledWith(
      client.runtime.rpc,
      expect.objectContaining({ eclob: GATED }),
    );
    expect(result.current.status).toBe("ok");
  });

  it("prices the aggregator alone at once when no Dropset market is available", async () => {
    renderHook(() => useRouterQuote(IN_MINT, OUT_MINT, 6, "1", true, false));
    await advance(QUOTE_DEBOUNCE_MS);
    expect(feedGatedLeg).not.toHaveBeenCalled();
    expect(quoteBestRoute).toHaveBeenCalledTimes(1);
    expect(quoteBestRoute).toHaveBeenCalledWith(
      client.runtime.rpc,
      expect.objectContaining({ eclob: null }),
    );
  });
});
