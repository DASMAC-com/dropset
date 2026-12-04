"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { pausedUntil, subscribeBreakers } from "@/lib/rpcBreaker";

// Notice under the header while every configured RPC endpoint's breaker is
// open (lib/rpcBreaker.ts), with a countdown to the next trial call. Modeled
// on the quote panel's RateLimitMessage. Presentation only: the breakers and
// the poll chains own the recovery, the last good data stays on screen, and
// swapping stays enabled (a transaction in flight is exempt from the
// breaker). It clears on the first success.
export function LiveDataPausedBanner() {
  const until = useSyncExternalStore(
    subscribeBreakers,
    pausedUntil,
    () => null,
  );
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (until === null) return;
    setNow(Date.now());
    const id = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(id);
  }, [until]);

  if (until === null) return null;
  const secondsLeft = Math.max(0, Math.ceil((until - now) / 1000));

  return (
    <div
      role="status"
      aria-live="polite"
      className="border-accent/40 border-b bg-accent/10 px-4 py-2 text-center text-accent text-sm"
    >
      <span className="font-medium">Live data paused.</span>{" "}
      <span className="text-foreground/80">
        The network is limiting requests. Retrying in{" "}
        <span className="font-mono tabular-nums">{secondsLeft}s</span>.
      </span>
    </div>
  );
}
