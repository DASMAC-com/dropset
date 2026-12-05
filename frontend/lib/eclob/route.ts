"use client";

import {
  type EclobRoute,
  type EclobRouteInput,
  platformFeeBpsFor,
  resolveEclobRoute as sdkResolveEclobRoute,
} from "@dropset/sdk";
import type { SolanaClientRuntime } from "@solana/client";
import { address } from "@solana/kit";
import {
  onchainMint,
  onchainTokenProgram,
  PROGRAM_FOR_KIND,
  stablecoinByMint,
} from "../data/currencies";
import { CLUSTER } from "../env";

type Rpc = SolanaClientRuntime["rpc"];

// Coalesces concurrent resolutions of the same pair. Transient by
// construction — the entry is dropped as soon as the lookup settles.
//
// A resolved route is never cached here. An `EclobRoute` carries `marketData`:
// the market account's raw bytes — the live order book — captured at resolve
// time, and both the quote and the swap builder price off exactly those bytes.
// Memoizing a route would freeze the book, and size `eclobSwap`'s `minOut`
// against page-load-time depth. The durable half, the route's *identity*
// (market, orientation, mints, token programs), is cached per unordered pair
// in ./pairMarket.ts, and the live bytes come from the market feed
// (./marketFeed.ts), so the swap page's quotes and book need no resolve.
const inFlight = new Map<string, Promise<EclobRoute | null>>();

const dedupKey = (fromMint: string, toMint: string): string =>
  `${fromMint}→${toMint}`;

// The route shape and the market-ceiling clamp both live in the SDK now — the
// route because the router owns resolution, and the clamp because it reads a
// field of that route. Re-exported here so app-side callers keep one import
// site for "the eCLOB route and what it permits".
export type { EclobRoute };
export { platformFeeBpsFor };

// The app-side half of route resolution, on its own: the supported-stablecoin
// gate plus the display-mint → on-chain-mint and token-program translation,
// stopping short of the SDK lookup. It also names the cluster, which fixes the
// program the SDK looks the market up under.
//
// Returns null on exactly the conditions that rule a pair out before any chain
// read — a missing or degenerate pair, or either side not being a supported
// stablecoin.
function eclobRouteInput(
  fromMint: string,
  toMint: string,
): EclobRouteInput | null {
  if (!fromMint || !toMint || fromMint === toMint) return null;
  if (!stablecoinByMint(fromMint) || !stablecoinByMint(toMint)) return null;
  return {
    cluster: CLUSTER,
    inputMint: address(onchainMint(fromMint)),
    outputMint: address(onchainMint(toMint)),
    inputTokenProgram: PROGRAM_FOR_KIND[onchainTokenProgram(fromMint)],
    outputTokenProgram: PROGRAM_FOR_KIND[onchainTokenProgram(toMint)],
  };
}

// Resolve the eCLOB route for a from→to pair. The market-orientation search
// itself lives in the SDK (`@dropset/sdk` → resolveEclobRoute); what stays here
// is the app-specific part the SDK can't know: the supported-stablecoin gate,
// and the last-moment substitution of the mock demo mints on localnet.
//
// The SDK takes mints in *on-chain* terms, while callers pass the real
// (display) mints — so `onchainMint` / `onchainTokenProgram` translate at this
// boundary. Both are the identity on mainnet. Passing the token programs
// explicitly also spares the SDK two mint-account reads per call.
//
// Returns null when either token isn't a supported stablecoin, the pair is
// degenerate, or no market exists for it on this cluster. Concurrent lookups of
// one pair are coalesced; nothing is cached — see `inFlight` above for why a
// route must not outlive its own resolution.
export async function resolveEclobRoute(
  rpc: Rpc,
  fromMint: string,
  toMint: string,
): Promise<EclobRoute | null> {
  const routeInput = eclobRouteInput(fromMint, toMint);
  if (!routeInput) return null;

  const key = dedupKey(fromMint, toMint);
  const pending = inFlight.get(key);
  if (pending) return pending;

  const promise = sdkResolveEclobRoute(rpc, routeInput, {
    commitment: "finalized",
  })
    // A rejection propagates to every caller sharing this lookup — callers that
    // treat a failure as "not yet" (the availability probe) keep doing so — but
    // it must not leave a poisoned entry behind, hence the unconditional drop.
    .finally(() => {
      if (inFlight.get(key) === promise) inFlight.delete(key);
    });
  inFlight.set(key, promise);
  return promise;
}
