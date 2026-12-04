import { BACKOFF_LOOPBACK_CAP_MS, BACKOFF_REMOTE_CAP_MS } from "./data/timings";

// The app's one backoff curve: every retry against the RPC endpoint waits on
// it, so a blocked or failing endpoint sees each caller's traffic fall to one
// call per window rather than one per fixed interval. The constants and their
// reasons live in data/timings.ts.

export const LOOPBACK_HOSTS = new Set([
  "localhost",
  "127.0.0.1",
  "0.0.0.0",
  "[::1]",
]);

export const isLoopbackUrl = (url: string): boolean =>
  LOOPBACK_HOSTS.has(new URL(url).hostname);

// Where the curve stops growing for an endpoint: low for a local validator,
// so `make demo` comes up promptly, a minute for anything remote.
export const backoffCapMs = (url: string): number =>
  isLoopbackUrl(url) ? BACKOFF_LOOPBACK_CAP_MS : BACKOFF_REMOTE_CAP_MS;

export type BackoffCurve = { baseMs: number; capMs: number };

// The delay after the `failures`th consecutive failure (one-based). The cap
// never pulls it below the base: a 15 s poller against a local validator is
// not made to retry faster than it polls.
export const backoffDelayMs = (
  failures: number,
  { baseMs, capMs }: BackoffCurve,
): number =>
  Math.min(Math.max(capMs, baseMs), baseMs * 2 ** (Math.max(failures, 1) - 1));

// The wait itself: a uniform draw between half the delay and the whole delay.
export const backoffWaitMs = (
  failures: number,
  curve: BackoffCurve,
  random: () => number = Math.random,
): number => {
  const delay = backoffDelayMs(failures, curve);
  return delay / 2 + random() * (delay / 2);
};

export type Backoff = {
  // Count one more failure and return the wait before the next attempt, never
  // shorter than `floorMs` (a provider's `Retry-After`).
  fail: (floorMs?: number) => number;
  // The first success: the next failure starts the curve over.
  reset: () => void;
  failures: () => number;
};

// A failure counter on the curve, for a retry loop that owns its own timer.
// `curve` may be a function, read at each failure, so a cap that depends on
// endpoints registered later is current when it is used.
// For a loop against the app's own endpoints, `createAppBackoff`
// (rpcBreaker.ts) supplies the curve.
export function createBackoff(
  curve: BackoffCurve | (() => BackoffCurve),
  random: () => number = Math.random,
): Backoff {
  let failures = 0;
  return {
    fail: (floorMs = 0) => {
      failures += 1;
      const current = typeof curve === "function" ? curve() : curve;
      return Math.max(floorMs, backoffWaitMs(failures, current, random));
    },
    reset: () => {
      failures = 0;
    },
    failures: () => failures,
  };
}
