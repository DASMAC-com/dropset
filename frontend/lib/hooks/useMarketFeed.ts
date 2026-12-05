"use client";

import type { Address } from "@solana/kit";
import { useSolanaClient } from "@solana/react-hooks";
import { useEffect, useState, useSyncExternalStore } from "react";
import {
  type FeedSnapshot,
  type MarketFeed,
  marketFeedFor,
} from "../eclob/marketFeed";

const NO_FEED: FeedSnapshot = { data: null, slot: null, status: "paused" };
const noop = () => () => {};

// Retain the market feed for `market` while mounted and enabled, and return
// it. The feed object is stable for a market, so a poll chain can read its
// snapshot at tick time without restarting on every notification.
export function useRetainedFeed(
  market: Address | null,
  enabled: boolean,
): MarketFeed | null {
  const client = useSolanaClient();
  const [feed, setFeed] = useState<MarketFeed | null>(null);

  useEffect(() => {
    if (!enabled || market === null) {
      setFeed(null);
      return;
    }
    const next = marketFeedFor(client.runtime, market);
    const release = next.retain();
    setFeed(next);
    return release;
  }, [client, market, enabled]);

  // The render after a market change still holds the old feed until the
  // effect runs; it must not pass for the new market's.
  return enabled && feed?.market === market ? feed : null;
}

// The feed's current bytes, slot and status, re-rendering on each change.
export function useFeedSnapshot(feed: MarketFeed | null): FeedSnapshot {
  return useSyncExternalStore(
    feed ? feed.subscribe : noop,
    () => (feed ? feed.snapshot() : NO_FEED),
    () => NO_FEED,
  );
}
