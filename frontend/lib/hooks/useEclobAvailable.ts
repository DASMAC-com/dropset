"use client";

import { usePairMarket } from "./usePairMarket";

export type EclobAvailability = "unknown" | "available" | "unavailable";

// Whether an eCLOB market exists on the current cluster for the given pair, in
// either orientation. "unknown" until the first check lands, so callers can
// avoid flashing an "unavailable" state while the lookup is in flight. Callers
// gate real behavior on "available" (the swap panel gates its eCLOB quote on
// it), so a miss must not be sticky where a market can still show up.
//
// The lookup, its cache and its retries are `usePairMarket`'s: one answer per
// unordered pair for the page, shared with the order book and the quote hooks,
// so a direction flip re-probes nothing and a pair whose market sits in the
// second orientation pays its first-orientation miss once. A miss is final on
// a deployed cluster (creating a market is an admin action) and re-probed on
// localnet, where the TUI bootstrap creates markets after the page is up.
export function useEclobAvailable(
  fromMint: string,
  toMint: string,
): EclobAvailability {
  const market = usePairMarket(fromMint, toMint);
  if (market === undefined) return "unknown";
  return market ? "available" : "unavailable";
}
