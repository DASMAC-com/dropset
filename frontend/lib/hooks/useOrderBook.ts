"use client";

import {
  type DropsetMarketView,
  decodeDropsetMarketView,
  initSimulator,
} from "@dropset/sdk";
import type { Address } from "@solana/kit";
import { useSolanaClient } from "@solana/react-hooks";
import { useEffect, useState } from "react";
import { stablecoinDecimals, stablecoinMint } from "../data/currencies";
import { ORDER_BOOK_DECODE_MS } from "../data/timings";
import { feedGateClocks } from "../eclob/marketFeed";
import { useFeedSnapshot, useRetainedFeed } from "./useMarketFeed";
import { usePairMarket } from "./usePairMarket";

// One side of the pair, resolved to the market's own base/quote orientation.
export type BookToken = { symbol: string; decimals: number };

export type OrderBookState = {
  // "idle" before the first decode lands (so the panel can stay hidden rather
  // than flash an empty book); "no-market" when no eCLOB market exists for the
  // pair on this cluster (the panel stays hidden); "ready" once a book has
  // been decoded at least once.
  status: "idle" | "no-market" | "ready";
  view: DropsetMarketView | null;
  // The resolved market account. Exposed so a consumer that watches the same
  // market from a different transport (the recent-fills subscription) can
  // filter on it without re-resolving the route itself.
  market: Address | null;
  // The market's own base/quote in display terms. Orientation is a property
  // of the market, not of the direction being traded, so these are invariant
  // under a from/to flip. Null until the market resolves.
  base: BookToken | null;
  quote: BookToken | null;
};

const INITIAL: OrderBookState = {
  status: "idle",
  view: null,
  market: null,
  base: null,
  quote: null,
};

const tokenFor = (symbol: string): BookToken => ({
  symbol,
  decimals: stablecoinDecimals(symbol),
});

// The on-chain order book for the selected pair, read from the market feed
// (lib/eclob/marketFeed.ts): one account subscription pushes the market's
// bytes, and this hook decodes them through the SDK's WASM binding — the
// engine's own decode, the one the swap simulator uses — so the ladder and the
// quote agree by construction. Its only request is the chain clock's
// throttled, shared `getBlockTime`.
//
// Expiry is dual-domain, so the held bytes are re-decoded every
// ORDER_BOOK_DECODE_MS against both clocks: a level expires on screen
// between pushes on a quiet market, with the slot taken from the feed's
// estimate rather than a `getSlot`. Paused while the tab is hidden.
export function useOrderBook(
  fromStablecoin: string,
  toStablecoin: string,
  enabled: boolean,
): OrderBookState {
  const client = useSolanaClient();
  const [state, setState] = useState<OrderBookState>(INITIAL);
  const pair = usePairMarket(
    stablecoinMint(fromStablecoin),
    stablecoinMint(toStablecoin),
    enabled,
  );
  const market = pair ? pair.market : null;
  const feed = useRetainedFeed(market, enabled);
  const { data } = useFeedSnapshot(feed);

  // The book belongs to the market, not to the direction it is traded in: the
  // pair lookup is keyed on the unordered pair, so a from/to flip lands on the
  // same market and orientation and has nothing to re-read or redraw.
  //
  // A pair switch clears the prior book, so the previous market's ladder never
  // sits beside the new pair's swap panel; the panel stays hidden until the
  // new market's first decode lands.
  useEffect(() => {
    if (!enabled) {
      setState(INITIAL);
      return;
    }
    if (pair === null) {
      setState({ ...INITIAL, status: "no-market" });
      return;
    }
    if (!pair || !feed || !data) {
      setState((s) => (s.market === market ? s : INITIAL));
      return;
    }
    const fromIsBase = pair.baseDisplayMint === stablecoinMint(fromStablecoin);
    const base = tokenFor(fromIsBase ? fromStablecoin : toStablecoin);
    const quote = tokenFor(fromIsBase ? toStablecoin : fromStablecoin);
    let cancelled = false;

    const decode = async () => {
      if (document.visibilityState !== "visible") return;
      try {
        await initSimulator();
        const clocks = await feedGateClocks(client.runtime.rpc, feed);
        if (cancelled || !clocks) return;
        const view = decodeDropsetMarketView(
          data,
          clocks.nowSlot,
          clocks.nowUnix,
        );
        setState({ status: "ready", view, market: pair.market, base, quote });
      } catch {
        // A failed decode (malformed bytes, the simulator not loading) leaves
        // the last good book on screen; the next tick tries again.
      }
    };
    void decode();
    const timer = window.setInterval(() => void decode(), ORDER_BOOK_DECODE_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [enabled, pair, market, feed, data, client, fromStablecoin, toStablecoin]);

  return state;
}
