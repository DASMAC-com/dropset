"use client";

import {
  type EclobRoute,
  getMarketHeaderDecoder,
  getMarketHeaderSize,
  PRICE_INFINITY,
  PRICE_ZERO,
} from "@dropset/sdk";
import type { SolanaClientRuntime } from "@solana/client";
import type { Address } from "@solana/kit";
import { onchainMint } from "../data/currencies";
import { IS_LOCALNET } from "../env";
import { resolveEclobRoute } from "./route";

type Rpc = SolanaClientRuntime["rpc"];

// The durable half of an eCLOB route: which market serves a pair, and its
// base/quote orientation. A market's address and orientation never change
// once it exists, so this is resolved once per page and shared. The bytes —
// the live book — are not part of it: they come from the market feed
// (./marketFeed.ts), which keeps them current.
export type PairMarket = {
  programAddress: Address;
  market: Address;
  // On-chain terms (the mock demo mints on localnet), as the swap instruction
  // and the simulator take them.
  baseMint: Address;
  quoteMint: Address;
  baseTokenProgram: Address;
  quoteTokenProgram: Address;
  // The display mint that is the market's base, so a caller holding display
  // mints can orient itself without translating them.
  baseDisplayMint: string;
};

// Keyed on the *unordered* pair: the market belongs to the pair, not to the
// direction it is traded in, so a from/to flip reuses the answer rather than
// re-probing, and a pair whose market sits in the second orientation pays the
// guaranteed-miss probe of the first only once.
const pairKey = (mintX: string, mintY: string): string =>
  mintX <= mintY ? `${mintX}|${mintY}` : `${mintY}|${mintX}`;

// pair → market, or null for a pair with no market. A miss is cached only off
// localnet: on a deployed cluster creating a market is an admin action, so a
// miss holds for the page's life, while on localnet the TUI bootstrap creates
// the markets routinely after the page has already probed.
const cache = new Map<string, PairMarket | null>();
const inFlight = new Map<string, Promise<PairMarket | null>>();

// The cached answer: a market, null for a known miss, undefined when the pair
// has not been resolved (or its miss was not cacheable).
export const cachedPairMarket = (
  mintX: string,
  mintY: string,
): PairMarket | null | undefined => cache.get(pairKey(mintX, mintY));

// Resolve the market for a pair in either orientation. One lookup per pair
// for the page's life once it hits; concurrent callers share one lookup, and
// a failed lookup is not cached (it rejects to every caller sharing it).
export async function resolvePairMarket(
  rpc: Rpc,
  mintX: string,
  mintY: string,
): Promise<PairMarket | null> {
  const key = pairKey(mintX, mintY);
  const cached = cache.get(key);
  if (cached !== undefined) return cached;
  const pending = inFlight.get(key);
  if (pending) return pending;

  const [mintA, mintB] = mintX <= mintY ? [mintX, mintY] : [mintY, mintX];
  const promise = resolveEclobRoute(rpc, mintA, mintB)
    .then((route) => {
      const found = route ? pairMarketOf(route, mintA, mintB) : null;
      if (found || !IS_LOCALNET) cache.set(key, found);
      return found;
    })
    .finally(() => {
      if (inFlight.get(key) === promise) inFlight.delete(key);
    });
  inFlight.set(key, promise);
  return promise;
}

// The route resolved for `fromMint → toMint` names `fromMint`'s side as the
// base on a sell and the quote on a buy.
const pairMarketOf = (
  route: EclobRoute,
  fromMint: string,
  toMint: string,
): PairMarket => ({
  programAddress: route.programAddress,
  market: route.market,
  baseMint: route.baseMint,
  quoteMint: route.quoteMint,
  baseTokenProgram: route.baseTokenProgram,
  quoteTokenProgram: route.quoteTokenProgram,
  baseDisplayMint: route.side === "sell" ? fromMint : toMint,
});

// The full route for one direction of the pair, priced off `marketData` —
// bytes the market feed holds, so building it reads nothing from the chain.
// The fee ceiling is header-decoded from those same bytes, as the SDK's own
// resolver does.
export function routeForDirection(
  pair: PairMarket,
  inputMint: string,
  marketData: Uint8Array,
): EclobRoute {
  const sell = onchainMint(inputMint) === pair.baseMint;
  return {
    programAddress: pair.programAddress,
    market: pair.market,
    marketData,
    baseMint: pair.baseMint,
    quoteMint: pair.quoteMint,
    baseTokenProgram: pair.baseTokenProgram,
    quoteTokenProgram: pair.quoteTokenProgram,
    side: sell ? "sell" : "buy",
    limitPriceBits: sell ? PRICE_ZERO : PRICE_INFINITY,
    outputMint: sell ? pair.quoteMint : pair.baseMint,
    outputTokenProgram: sell ? pair.quoteTokenProgram : pair.baseTokenProgram,
    maxPlatformFeeBps: getMarketHeaderDecoder().decode(
      marketData.subarray(0, getMarketHeaderSize()),
    ).maxPlatformFeeBps,
  };
}

// Test seam: forget every resolution.
export function resetPairMarkets(): void {
  cache.clear();
  inFlight.clear();
}
