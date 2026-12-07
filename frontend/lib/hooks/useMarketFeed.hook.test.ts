import { type Address, address } from "@solana/kit";
import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { type MarketFeed, marketFeedFor } from "../eclob/marketFeed";
import { useRetainedFeed } from "./useMarketFeed";

// vi.mock is hoisted above these imports, so the hook sees the mocks below.
// The client is the effect's dependency, so it must be one object for the
// test's life: a fresh one per render would re-run the effect every render.
const { client } = vi.hoisted(() => ({ client: { runtime: { rpc: {} } } }));
vi.mock("@solana/react-hooks", () => ({ useSolanaClient: () => client }));

vi.mock("../eclob/marketFeed", () => ({ marketFeedFor: vi.fn() }));

const MARKET_A = address("SysvarC1ock11111111111111111111111111111111");
const MARKET_B = address("SysvarRent111111111111111111111111111111111");

// A feed for each market, as `marketFeedFor` caches them, whose `retain`
// records the release it hands back.
const feeds = new Map<Address, MarketFeed>();
const releases = new Map<Address, ReturnType<typeof vi.fn>>();
const fakeFeed = (market: Address): MarketFeed => {
  const release = vi.fn();
  releases.set(market, release);
  return {
    market,
    retain: vi.fn(() => release),
    snapshot: vi.fn(),
    subscribe: vi.fn(),
    slot: {} as MarketFeed["slot"],
  };
};

beforeEach(() => {
  feeds.clear();
  releases.clear();
  vi.mocked(marketFeedFor).mockReset();
  vi.mocked(marketFeedFor).mockImplementation((_runtime, market) => {
    let feed = feeds.get(market);
    if (!feed) {
      feed = fakeFeed(market);
      feeds.set(market, feed);
    }
    return feed;
  });
});

// Render the hook, recording what every render returned, not only the last.
const renderRetained = (market: Address | null, enabled: boolean) => {
  const seen: (MarketFeed | null)[] = [];
  const hook = renderHook(
    (props: { market: Address | null; enabled: boolean }) => {
      const feed = useRetainedFeed(props.market, props.enabled);
      seen.push(feed);
      return feed;
    },
    { initialProps: { market, enabled } },
  );
  return { ...hook, seen };
};

describe("useRetainedFeed", () => {
  it("retains the feed on mount and releases it on unmount", () => {
    const { result, unmount } = renderRetained(MARKET_A, true);
    const feed = feeds.get(MARKET_A);
    expect(result.current).toBe(feed);
    expect(feed?.retain).toHaveBeenCalledTimes(1);
    expect(releases.get(MARKET_A)).not.toHaveBeenCalled();

    unmount();
    expect(releases.get(MARKET_A)).toHaveBeenCalledTimes(1);
  });

  it("retains nothing while disabled or without a market", () => {
    const disabled = renderRetained(MARKET_A, false);
    const noMarket = renderRetained(null, true);
    expect(disabled.result.current).toBeNull();
    expect(noMarket.result.current).toBeNull();
    expect(marketFeedFor).not.toHaveBeenCalled();
  });

  it("releases the feed when disabled", () => {
    const { result, rerender } = renderRetained(MARKET_A, true);
    rerender({ market: MARKET_A, enabled: false });
    expect(result.current).toBeNull();
    expect(releases.get(MARKET_A)).toHaveBeenCalledTimes(1);
  });

  it("never returns the old market's feed for the new market", () => {
    const { result, rerender, seen } = renderRetained(MARKET_A, true);
    const feedA = feeds.get(MARKET_A);
    expect(result.current).toBe(feedA);
    const before = seen.length;

    rerender({ market: MARKET_B, enabled: true });
    const afterSwap = seen.slice(before);
    // The render before the effect swaps feeds still holds the old one; the
    // guard turns it into null rather than pass it off for the new market's.
    expect(afterSwap[0]).toBeNull();
    expect(afterSwap).not.toContain(feedA);
    expect(result.current).toBe(feeds.get(MARKET_B));
    expect(releases.get(MARKET_A)).toHaveBeenCalledTimes(1);
    expect(feeds.get(MARKET_B)?.retain).toHaveBeenCalledTimes(1);
  });
});
