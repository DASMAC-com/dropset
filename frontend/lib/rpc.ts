import type { SolanaClientRuntime } from "@solana/client";
import {
  createDefaultRpcTransport,
  createSolanaRpcFromTransport,
  createSolanaRpcSubscriptions,
  type RpcTransport,
} from "@solana/kit";
import { createBackoff, isLoopbackUrl } from "./backoff";
import { BACKOFF_BASE_MS, CLUSTER_CHECK_TIMEOUT_MS } from "./data/timings";
import {
  absoluteUrl,
  CLUSTER,
  type Cluster,
  FALLBACK_RPC_URL,
  FALLBACK_WS_URL,
  RPC_PROXY,
  RPC_RELAY,
} from "./env";
import {
  appBackoffCapMs,
  breakerTransport,
  markInFlight,
  onBreakerClosed,
  RpcPausedError,
  setAppEndpoints,
} from "./rpcBreaker";
import {
  RPC_PROXY_METHODS,
  RPC_PROXY_PATH,
  RPC_RELAY_PATH,
} from "./rpcMethods";

// Solana mainnet-beta's genesis hash, the chain's permanent identity. Mirrors
// the TUI's `MAINNET_GENESIS_HASH` (tui/src/cluster.rs).
export const MAINNET_GENESIS_HASH =
  "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d";

// Hostname of an endpoint, for the provider note: never the full URL, which
// carries the API key in its path or query.
export const endpointHost = (url: string): string => new URL(url).hostname;

// Refuse a mainnet build pointed at a local validator: it would route to
// DFlow against a chain it cannot see. Throws, naming the variable to fix.
// The converse is left unchecked: a localnet build may legitimately reach
// its validator over a LAN address (a phone on the same network).
export function assertEndpointMatchesCluster(
  name: string,
  url: string,
  cluster: Cluster,
): void {
  if (cluster === "mainnet" && isLoopbackUrl(url)) {
    throw new Error(
      `${name} points at a local validator (${endpointHost(url)}) but NEXT_PUBLIC_CLUSTER is mainnet. Set NEXT_PUBLIC_CLUSTER=localnet, or point it at a mainnet provider.`,
    );
  }
}

// A transport that sends to `primary` and retries a failed call on
// `fallback`. A transport throws only when the provider fails (network error,
// any non-2xx: a 429, or a 403 from the key's origin restriction); a JSON-RPC
// error comes back as a normal response, so a rejected transaction is never
// replayed on the second provider. A caller's abort is respected, never
// retried. There is no cooldown of its own: the primary's breaker
// (rpcBreaker.ts) refuses locally while it is open, so the primary is skipped
// while its breaker is open, and with both breakers open the call fails with
// `RpcPausedError`.
export function createFailoverTransport(
  primary: RpcTransport,
  fallback: RpcTransport,
  { onFailover }: { onFailover?: (error: unknown) => void } = {},
): RpcTransport {
  return (async (config: Parameters<RpcTransport>[0]) => {
    try {
      return await primary(config);
    } catch (error) {
      if (config.signal?.aborted) throw error;
      // A paused primary sent nothing, so there is no failure to report.
      if (!(error instanceof RpcPausedError)) onFailover?.(error);
    }
    return fallback(config);
  }) as RpcTransport;
}

// One endpoint's transport behind its breaker: what the cluster gate guards.
export const endpointTransport = (url: string): RpcTransport =>
  breakerTransport(url, createDefaultRpcTransport({ url }));

// Send a call whose method is in `methods` through `listed`, and any other
// straight to `unlisted`. The keyed route refuses a method off its list, so
// a library that starts calling a new one keeps working on the public
// endpoint rather than failing at the route.
export function createMethodRouter(
  listed: RpcTransport,
  unlisted: RpcTransport,
  methods: ReadonlySet<string> = RPC_PROXY_METHODS,
): RpcTransport {
  return ((config: Parameters<RpcTransport>[0]) =>
    methods.has((config.payload as { method?: string } | null)?.method ?? "")
      ? listed(config)
      : unlisted(config)) as RpcTransport;
}

// The keyed route's absolute URL on this page's origin, or null when the
// route is off or there is no page (a server render, which sends no RPC).
const primaryUrl = (): string | null =>
  RPC_PROXY && typeof window !== "undefined"
    ? absoluteUrl(RPC_PROXY_PATH)
    : null;

// The app's RPC transport, built once per page. With the keyed route on, a
// listed method goes to the route with the standing endpoint behind it, an
// unlisted one to the standing endpoint alone (`createMethodRouter`); with it
// off, every call goes to the standing endpoint. Each endpoint is
// gate(breaker(transport)), the route one endpoint like any other: a route
// whose provider serves another chain is refused and the call fails over to
// the fallback; a fallback serving another chain is refused outright. The
// breakers and the gate are module scope already, so one stack serves every
// client the page builds and the in-flight handle below.
let appTransport: RpcTransport | undefined;
const getAppTransport = (): RpcTransport => {
  if (appTransport) return appTransport;
  const primary = primaryUrl();
  setAppEndpoints(primary ? [primary, FALLBACK_RPC_URL] : [FALLBACK_RPC_URL]);
  const fallback = clusterGate.guard(
    FALLBACK_RPC_URL,
    endpointTransport(FALLBACK_RPC_URL),
  );
  appTransport = primary
    ? createMethodRouter(
        createFailoverTransport(
          clusterGate.guard(primary, endpointTransport(primary)),
          fallback,
          {
            onFailover: (error) =>
              console.warn(
                `[rpc] the keyed route failed; using ${endpointHost(FALLBACK_RPC_URL)}`,
                error,
              ),
          },
        ),
        fallback,
      )
    : fallback;
  return appTransport;
};

// The relay's websocket URL on this page's origin, or null when the relay is
// off or there is no page.
const relayUrl = (): string | null => {
  if (!RPC_RELAY || typeof window === "undefined") return null;
  const url = new URL(absoluteUrl(RPC_RELAY_PATH));
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.toString();
};

// The app's RPC runtime over that transport. Subscriptions take one socket:
// the keyed relay when it is on, else the standing endpoint's. They never
// fail over to the other: a refused or dropped relay socket is one failed
// session, after three in a row the market feed takes its poll fallback
// (whose reads go through the route) before trying the relay again, and the
// trades tape re-subscribes. The websocket cannot be asked its genesis,
// so its consumers wait on the verdict of the RPC endpoint from the same
// provider (`subscriptionsRpcUrl`).
export function createAppRuntime(): SolanaClientRuntime {
  return {
    rpc: createSolanaRpcFromTransport(
      getAppTransport(),
    ) as SolanaClientRuntime["rpc"],
    rpcSubscriptions: createSolanaRpcSubscriptions(
      relayUrl() ?? FALLBACK_WS_URL,
    ),
  };
}

// The same transport, for the reads of a swap already in flight that no
// method name identifies (the realized-fill
// `getTransaction`): every call is sent even while a breaker is open, since a
// person asked for it and funds may be moving. Use it for nothing else; the
// trades tape's `getTransaction` goes through `createAppRuntime`'s handle and
// stays paused.
let inFlightRpc: SolanaClientRuntime["rpc"] | undefined;
export const getInFlightRpc = (): SolanaClientRuntime["rpc"] => {
  inFlightRpc ??= createSolanaRpcFromTransport(
    markInFlight(getAppTransport()),
  ) as SolanaClientRuntime["rpc"];
  return inFlightRpc;
};

// The RPC endpoint whose provider serves the subscriptions' websocket: the
// keyed route when the relay is on (both reach the keyed provider), else the
// standing endpoint.
export const subscriptionsRpcUrl = (): string =>
  (relayUrl() && primaryUrl()) || FALLBACK_RPC_URL;

// The one-line note naming the live provider, so a post-event deploy still
// pointed at the paid endpoint is visible in any browser console. The route
// hides the keyed provider's host from the browser by design.
export function providerNote(): string {
  const fallback = endpointHost(FALLBACK_RPC_URL);
  return RPC_PROXY
    ? `[rpc] ${CLUSTER}: primary the keyed route (${RPC_PROXY_PATH}), fallback ${fallback}; subscriptions ${RPC_RELAY ? `the keyed relay (${RPC_RELAY_PATH})` : fallback}`
    : `[rpc] ${CLUSTER}: ${fallback} (no primary configured)`;
}

// Whether a genesis hash is the chain the build targets. A test validator
// mints a fresh genesis on every spawn, so localnet has no hash to match;
// it only has to not be mainnet (the TUI's `Identity::of_local` rule).
export const genesisMatchesCluster = (seen: string, cluster: Cluster) =>
  cluster === "mainnet"
    ? seen === MAINNET_GENESIS_HASH
    : seen !== MAINNET_GENESIS_HASH;

// Thrown in place of any call to an endpoint whose chain is not the build's
// cluster. The failover transport treats it like any provider failure, so a
// mismatched primary is skipped for the fallback.
export class ClusterMismatchError extends Error {
  constructor(url: string, cluster: Cluster) {
    super(
      `${endpointHost(url)} does not serve NEXT_PUBLIC_CLUSTER=${cluster}; refusing to use it`,
    );
    this.name = "ClusterMismatchError";
  }
}

// "verified" once some endpoint serves the build's cluster; "mismatch" once
// every endpoint has answered with another chain; "pending" until either.
export type ClusterStatus = "pending" | "verified" | "mismatch";

export type ClusterGate = {
  // Wrap one endpoint's transport so every call first checks that endpoint's
  // genesis (once per page load) and is refused on another chain.
  guard: (url: string, transport: RpcTransport) => RpcTransport;
  // Check one endpoint's genesis up front, for a consumer that passes the
  // bare URL on rather than calling through a guarded transport (MetaMask
  // Connect). Registers the endpoint like `guard`, so `probe` and `status`
  // count it; resolves whether it serves the build's cluster, and rejects on
  // an unreadable genesis.
  verify: (url: string, transport: RpcTransport) => Promise<boolean>;
  // Check every guarded endpoint now, without waiting for app traffic.
  probe: () => void;
  status: () => ClusterStatus;
  // Whether this one endpoint has answered with the build's cluster.
  verified: (url: string) => boolean;
  // While anyone is subscribed and the status is pending, the gate probes on
  // its own, on the backoff curve from `retryMs` and again whenever a breaker
  // closes: a panel gated on the status sends no traffic that would ask
  // again.
  subscribe: (listener: () => void) => () => void;
};

// A promise that also rejects once `signal` aborts, so a caller's abort frees
// it from a genesis check it shares with other calls.
const untilAborted = <T>(promise: Promise<T>, signal?: AbortSignal) =>
  signal
    ? new Promise<T>((resolve, reject) => {
        const onAbort = () => reject(signal.reason);
        if (signal.aborted) {
          // The shared promise still settles later; nobody else may await it.
          promise.catch(() => {});
          return onAbort();
        }
        signal.addEventListener("abort", onAbort, { once: true });
        promise
          .then(resolve, reject)
          .finally(() => signal.removeEventListener("abort", onAbort));
      })
    : promise;

// Each endpoint is checked on its own: a failover pair whose two sides serve
// different chains would otherwise pass on whichever side answered first.
// Verdicts are keyed by URL, so the clients a page rebuilds share them. An
// unreadable genesis (an error, or no answer within `timeoutMs`) is a
// transport problem, not a wrong chain: the next call asks again rather than
// pinning the endpoint refused. With the endpoint's breaker open, that re-ask
// is refused locally and sends nothing. A wrong-chain verdict is permanent.
export function createClusterGate(
  cluster: Cluster,
  {
    timeoutMs = CLUSTER_CHECK_TIMEOUT_MS,
    retryMs = BACKOFF_BASE_MS,
    capMs = appBackoffCapMs,
    onRecovered = onBreakerClosed,
    random = Math.random,
  }: {
    timeoutMs?: number;
    retryMs?: number;
    capMs?: () => number;
    onRecovered?: (listener: () => void) => () => void;
    random?: () => number;
  } = {},
): ClusterGate {
  const transports = new Map<string, RpcTransport>();
  const checks = new Map<string, Promise<boolean>>();
  const verdicts = new Map<string, boolean>();
  const listeners = new Set<() => void>();
  const backoff = createBackoff(
    () => ({ baseMs: retryMs, capMs: capMs() }),
    random,
  );
  let retry: ReturnType<typeof setTimeout> | undefined;
  let stopRecovery: (() => void) | undefined;

  const check = (url: string, transport: RpcTransport): Promise<boolean> => {
    let pending = checks.get(url);
    if (!pending) {
      const timeout = AbortSignal.timeout(timeoutMs);
      pending = untilAborted(
        createSolanaRpcFromTransport(transport)
          .getGenesisHash()
          .send({ abortSignal: timeout }),
        timeout,
      ).then(
        (seen) => {
          const ok = genesisMatchesCluster(seen, cluster);
          if (!ok)
            console.error(
              `[rpc] ${endpointHost(url)} serves genesis ${seen}, not NEXT_PUBLIC_CLUSTER=${cluster}; refusing it`,
            );
          verdicts.set(url, ok);
          if (status() !== "pending") stopRetry();
          for (const listener of listeners) listener();
          return ok;
        },
        (error) => {
          checks.delete(url);
          throw error;
        },
      );
      checks.set(url, pending);
    }
    return pending;
  };

  const status = (): ClusterStatus => {
    const seen = [...verdicts.values()];
    if (seen.includes(true)) return "verified";
    return seen.length > 0 && seen.length === transports.size
      ? "mismatch"
      : "pending";
  };

  const probeAll = () =>
    Promise.allSettled(
      [...transports].map(([url, transport]) => check(url, transport)),
    );
  const probe = () => {
    void probeAll();
  };
  const stopRetry = () => {
    clearTimeout(retry);
    retry = undefined;
    stopRecovery?.();
    stopRecovery = undefined;
  };
  const active = () => listeners.size > 0 && status() === "pending";
  // One probe, then the next on the curve while still pending. Superseded by
  // a recovery, which clears the timer and probes at once.
  const probeLoop = () => {
    clearTimeout(retry);
    retry = undefined;
    void probeAll().then(() => {
      if (active() && retry === undefined)
        retry = setTimeout(probeLoop, backoff.fail());
    });
  };
  const startRetry = () => {
    if (stopRecovery) return;
    backoff.reset();
    stopRecovery = onRecovered(() => {
      if (!active()) return;
      backoff.reset();
      probeLoop();
    });
    probeLoop();
  };

  return {
    guard: (url, transport) => {
      transports.set(url, transport);
      return (async (config: Parameters<RpcTransport>[0]) => {
        if (!(await untilAborted(check(url, transport), config.signal)))
          throw new ClusterMismatchError(url, cluster);
        return transport(config);
      }) as RpcTransport;
    },
    verify: (url, transport) => {
      transports.set(url, transport);
      return check(url, transport);
    },
    probe,
    status,
    verified: (url) => verdicts.get(url) === true,
    subscribe: (listener) => {
      listeners.add(listener);
      if (status() === "pending") startRetry();
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0) stopRetry();
      };
    },
  };
}

// The page's one gate, shared by every client `createAppRuntime` builds.
export const clusterGate = createClusterGate(CLUSTER);
