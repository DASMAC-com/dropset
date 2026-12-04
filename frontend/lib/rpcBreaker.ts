import {
  isSolanaError,
  type RpcTransport,
  SOLANA_ERROR__RPC__TRANSPORT_HTTP_ERROR,
} from "@solana/kit";
import {
  type BackoffCurve,
  backoffCapMs,
  backoffWaitMs,
  isLoopbackUrl,
} from "./backoff";
import {
  BACKOFF_BASE_MS,
  BACKOFF_LOOPBACK_CAP_MS,
  BACKOFF_REMOTE_CAP_MS,
  BREAKER_NETWORK_FAILURE_THRESHOLD,
} from "./data/timings";

// One circuit breaker per RPC endpoint URL, at module scope, so every client
// the page builds shares it. It sits directly above the endpoint's transport,
// beneath the cluster gate and the failover: genesis checks pass through it
// too, so a blocked endpoint sees one trial call per window from the whole
// tab, whoever is asking. Breaker state is per tab by design: a second tab
// makes a second trial call per window, which costs nothing worth sharing
// state for.

export type BreakerState = "closed" | "open" | "trial";

// Thrown locally, with nothing sent, for a call to an endpoint whose breaker
// is open. The failover treats it like any provider failure and moves on to
// the next endpoint; with every breaker open it reaches the caller, whose
// last good data stays on screen.
export class RpcPausedError extends Error {
  readonly retryAt: number;
  constructor(url: string, retryAt: number) {
    super(`${new URL(url).hostname} is paused after failing; nothing was sent`);
    this.name = "RpcPausedError";
    this.retryAt = retryAt;
  }
}

// The transport config with the one flag the app adds: a call for a swap or
// vault transaction already in flight (see `markInFlight`).
type BreakerConfig = Parameters<RpcTransport>[0] & { inFlight?: boolean };

// Methods a person asked for, with funds possibly moving: sent even while the
// breaker is open. They are bounded by the 120 s confirmation timeout, and
// their outcomes still feed the count. `getTransaction` is not here by name,
// because the trades tape sends it in bulk; the realized-fill read reaches
// the exemption through the in-flight handle instead.
export const EXEMPT_METHODS: ReadonlySet<string> = new Set([
  "sendTransaction",
  "getLatestBlockhash",
  "getEpochInfo",
  "getSignatureStatuses",
]);

const isExempt = (config: BreakerConfig): boolean =>
  config.inFlight === true ||
  EXEMPT_METHODS.has(
    (config.payload as { method?: string } | null)?.method ?? "",
  );

// Tag every call through `transport` as part of a transaction in flight, so
// each endpoint's breaker sends it regardless of state. The tag rides the
// transport config, which the cluster gate and the failover pass through
// unchanged.
export const markInFlight = (transport: RpcTransport): RpcTransport =>
  ((config: Parameters<RpcTransport>[0]) =>
    transport({ ...config, inFlight: true } as BreakerConfig)) as RpcTransport;

// What one call says about the endpoint. "blocked": the provider refused us
// (403, or 429). "network": it could not answer (a network error, a timeout,
// or any 5xx, which is what a proxy route returns when its provider is
// unreachable). "neutral": the call says nothing about the endpoint (the
// caller aborted, or a 4xx that is the request's fault). A JSON-RPC error
// arrives inside a 2xx and never reaches here: it is a success.
export type CallOutcome = "success" | "blocked" | "network" | "neutral";

export function classifyFailure(
  error: unknown,
  signal?: AbortSignal,
): CallOutcome {
  if (signal?.aborted) {
    const reason = signal.reason as { name?: string } | undefined;
    return reason?.name === "TimeoutError" ? "network" : "neutral";
  }
  if (isSolanaError(error, SOLANA_ERROR__RPC__TRANSPORT_HTTP_ERROR)) {
    const { statusCode } = error.context;
    if (statusCode === 403 || statusCode === 429) return "blocked";
    return statusCode >= 500 ? "network" : "neutral";
  }
  return "network";
}

// A `Retry-After` the provider sent with a refusal, in milliseconds, where the
// transport error carries the response headers (and the browser exposed it).
export function retryAfterMs(
  error: unknown,
  now: number = Date.now(),
): number | undefined {
  if (!isSolanaError(error, SOLANA_ERROR__RPC__TRANSPORT_HTTP_ERROR))
    return undefined;
  const raw = (
    error.context.headers as { get?: (name: string) => string | null }
  )?.get?.("retry-after");
  if (!raw) return undefined;
  const seconds = Number(raw);
  if (Number.isFinite(seconds)) return Math.max(0, seconds * 1000);
  const at = Date.parse(raw);
  return Number.isFinite(at) ? Math.max(0, at - now) : undefined;
}

export type Breaker = {
  url: string;
  state: () => BreakerState;
  // When the open window ends, and the next call is the trial; null while
  // closed.
  retryAt: () => number | null;
  // Whether this call may be sent. An open breaker past its window admits
  // one call, the trial, and holds the rest until it settles.
  admit: (exempt: boolean) => boolean;
  record: (outcome: CallOutcome, floorMs?: number) => void;
};

export type BreakerOptions = {
  curve?: BackoffCurve;
  threshold?: number;
  now?: () => number;
  random?: () => number;
  // Every state change, and separately every return to closed.
  onChange?: () => void;
  onClose?: () => void;
};

export function createBreaker(
  url: string,
  {
    curve = { baseMs: BACKOFF_BASE_MS, capMs: backoffCapMs(url) },
    threshold = BREAKER_NETWORK_FAILURE_THRESHOLD,
    now = () => Date.now(),
    random = () => Math.random(),
    onChange,
    onClose,
  }: BreakerOptions = {},
): Breaker {
  let state: BreakerState = "closed";
  let networkFailures = 0;
  // How many times it has opened since it was last closed: the curve's n.
  let openings = 0;
  let openUntil = 0;

  const open = (floorMs = 0) => {
    openings += 1;
    openUntil =
      now() + Math.max(floorMs, backoffWaitMs(openings, curve, random));
    state = "open";
    onChange?.();
  };

  return {
    url,
    state: () => state,
    retryAt: () => (state === "closed" ? null : openUntil),
    admit: (exempt) => {
      if (state === "closed" || exempt) return true;
      if (state === "open" && now() >= openUntil) {
        state = "trial";
        onChange?.();
        return true;
      }
      return false;
    },
    record: (outcome, floorMs) => {
      switch (outcome) {
        case "success": {
          const wasClosed = state === "closed";
          networkFailures = 0;
          openings = 0;
          state = "closed";
          if (!wasClosed) {
            onChange?.();
            onClose?.();
          }
          return;
        }
        case "blocked":
        case "network":
          if (outcome === "network") networkFailures += 1;
          // A failed trial reopens with the next window. A failure while
          // already open (an exempt call) is counted, but the window stands.
          if (state === "trial") open(floorMs);
          else if (
            state === "closed" &&
            (outcome === "blocked" || networkFailures >= threshold)
          )
            open(floorMs);
          return;
        case "neutral":
          // A trial that told us nothing (the caller aborted it) hands the
          // trial to the next call; the window already passed.
          if (state === "trial") {
            state = "open";
            onChange?.();
          }
          return;
      }
    },
  };
}

// Send through `breaker`: refuse locally while it is open, and feed every
// outcome back to it.
export function createBreakerTransport(
  breaker: Breaker,
  transport: RpcTransport,
): RpcTransport {
  return (async (config: BreakerConfig) => {
    if (!breaker.admit(isExempt(config)))
      throw new RpcPausedError(breaker.url, breaker.retryAt() ?? Date.now());
    try {
      const response = await transport(config);
      breaker.record("success");
      return response;
    } catch (error) {
      breaker.record(
        classifyFailure(error, config.signal),
        retryAfterMs(error),
      );
      throw error;
    }
  }) as RpcTransport;
}

// ───────────── The page's breakers ─────────────

const breakers = new Map<string, Breaker>();
const changeListeners = new Set<() => void>();
const closeListeners = new Set<() => void>();
// The endpoints the app runtime reads from; the banner shows while every one
// of them is open.
let appEndpoints: readonly string[] = [];

const notify = (listeners: Set<() => void>) => {
  for (const listener of listeners) listener();
};

// The one breaker for `url`, created on first use.
export function breakerFor(url: string): Breaker {
  let breaker = breakers.get(url);
  if (!breaker) {
    breaker = createBreaker(url, {
      onChange: () => notify(changeListeners),
      onClose: () => notify(closeListeners),
    });
    breakers.set(url, breaker);
  }
  return breaker;
}

export const breakerTransport = (
  url: string,
  transport: RpcTransport,
): RpcTransport => createBreakerTransport(breakerFor(url), transport);

export function setAppEndpoints(urls: readonly string[]): void {
  appEndpoints = urls;
  notify(changeListeners);
}

// When live data resumes: null unless every app endpoint's breaker is open (or
// on its trial), else the earliest window's end. A primitive, so a React
// external-store snapshot of it is stable.
export function pausedUntil(): number | null {
  if (appEndpoints.length === 0) return null;
  let earliest = Number.POSITIVE_INFINITY;
  for (const url of appEndpoints) {
    const at = breakerFor(url).retryAt();
    if (at === null) return null;
    earliest = Math.min(earliest, at);
  }
  return earliest;
}

// Any breaker's state changed.
export function subscribeBreakers(listener: () => void): () => void {
  changeListeners.add(listener);
  return () => changeListeners.delete(listener);
}

// Any breaker closed: the endpoint is answering again.
export function onBreakerClosed(listener: () => void): () => void {
  closeListeners.add(listener);
  return () => closeListeners.delete(listener);
}

// The curve's cap for callers that do not know which endpoint serves them (a
// poll chain): the loopback cap only when every app endpoint is local.
export const appBackoffCapMs = (): number =>
  appEndpoints.length > 0 && appEndpoints.every(isLoopbackUrl)
    ? BACKOFF_LOOPBACK_CAP_MS
    : BACKOFF_REMOTE_CAP_MS;

// Test seam: forget every breaker and endpoint.
export function resetBreakers(): void {
  breakers.clear();
  appEndpoints = [];
}
