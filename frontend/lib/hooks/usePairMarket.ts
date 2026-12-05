"use client";

import { useSolanaClient } from "@solana/react-hooks";
import { useEffect, useState } from "react";
import { BACKOFF_BASE_MS } from "../data/timings";
import {
  cachedPairMarket,
  type PairMarket,
  resolvePairMarket,
} from "../eclob/pairMarket";
import { IS_LOCALNET } from "../env";
import { createAppBackoff } from "../rpcBreaker";

// The market serving a pair, in either direction: the market, null when the
// pair has none, undefined until the first lookup lands (so a caller can avoid
// flashing "unavailable" while it is in flight). The answer is cached at module
// scope per unordered pair (lib/eclob/pairMarket.ts), so every consumer after
// the first, and every direction flip, reads it without a request.
//
// The probe reschedules itself, because nothing else would: the effect re-runs
// only when the pair or client changes, so one early failure would otherwise
// latch for the page's life — exactly the `make demo` case, where the frontend
// serves before the validator accepts connections. A failure retries on the
// backoff curve; a localnet miss, which is not final there (the TUI bootstrap
// creates the markets after the page is up), looks again at the curve's base.
export function usePairMarket(
  mintX: string,
  mintY: string,
  enabled = true,
): PairMarket | null | undefined {
  const client = useSolanaClient();
  // Held with the pair it answers, so the render between a pair change and
  // this effect re-running reads "not yet" rather than the old pair's market.
  const key = `${mintX}|${mintY}|${enabled}`;
  const [held, setHeld] = useState<{
    key: string;
    value: PairMarket | null | undefined;
  }>(() => ({ key, value: cachedPairMarket(mintX, mintY) }));

  useEffect(() => {
    const setState = (value: PairMarket | null | undefined) =>
      setHeld({ key, value });
    if (!enabled) {
      setState(undefined);
      return;
    }
    // A degenerate pair has no market, and asks nothing to know it.
    if (!mintX || !mintY || mintX === mintY) {
      setState(null);
      return;
    }
    const cached = cachedPairMarket(mintX, mintY);
    setState(cached);
    if (cached !== undefined) return;

    let cancelled = false;
    let retry: number | undefined;
    const backoff = createAppBackoff();
    const probe = () => {
      resolvePairMarket(client.runtime.rpc, mintX, mintY).then(
        (found) => {
          if (cancelled) return;
          setState(found);
          backoff.reset();
          if (found === null && IS_LOCALNET) {
            retry = window.setTimeout(probe, BACKOFF_BASE_MS);
          }
        },
        // A failed lookup is not an answer: stay undefined and retry.
        () => {
          if (cancelled) return;
          retry = window.setTimeout(probe, backoff.fail());
        },
      );
    };
    probe();
    return () => {
      cancelled = true;
      if (retry !== undefined) window.clearTimeout(retry);
    };
  }, [client, mintX, mintY, enabled, key]);

  if (held.key === key) return held.value;
  // A cached answer needs no effect round-trip; anything else is "not yet".
  return enabled ? cachedPairMarket(mintX, mintY) : undefined;
}
