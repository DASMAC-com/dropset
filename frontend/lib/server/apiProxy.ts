// Server-only: imported by the route handlers under app/api/ and by
// next.config.ts, never by a client module, because it reads the third-party
// API keys. A key here is a server-only variable (never NEXT_PUBLIC_), so it
// stays out of the browser bundle; the browser calls the relative route and
// the handler adds the key on the way upstream.
//
// Jupiter's key is optional: unset, the handler forwards keyless to the
// public endpoint, and next.config.ts leaves the browser calling that endpoint
// directly (see `proxyFlags`). DFlow's endpoint is selected explicitly instead
// (see `dflowEndpoint`): its routes serve only the keyed production endpoint,
// and refuse a request without the key.

import {
  DFLOW_ORDER_URLS,
  DFLOW_QUOTE_URLS,
  JUPITER_SEARCH_URLS,
  type UpstreamUrls,
} from "../upstreams";
import type { ClientLimiter } from "./clientLimit";

// An unresolved 1Password reference. Locally the key's variable holds one in
// the git-ignored .env.local, and `make frontend` resolves it through `op run`;
// a bare `pnpm dev` hands the reference through literally, which is a
// configuration error, not a key.
const OP_REFERENCE = /^op:\/\//;

export type KeyedUpstream = {
  // The server-only variable holding the key.
  keyVar: string;
  // Where a request goes with the key, and where it goes without one; null
  // when the route refuses to forward without the key.
  keyedUrl: string;
  keylessUrl: string | null;
};

// The URLs live in lib/upstreams.ts, shared with the browser's keyless
// defaults in lib/env.ts. DFlow's routes are keyed-only: the browser calls
// them only under DFLOW_ENDPOINT=production, so a key missing at request time
// is a 500, never a silent fall back to the developer endpoint.
const keyed = (
  keyVar: string,
  urls: UpstreamUrls,
  keyless: boolean,
): KeyedUpstream => ({
  keyVar,
  keyedUrl: urls.keyed,
  keylessUrl: keyless ? urls.keyless : null,
});
export const DFLOW_QUOTE_UPSTREAM = keyed(
  "DFLOW_API_KEY",
  DFLOW_QUOTE_URLS,
  false,
);
export const DFLOW_ORDER_UPSTREAM = keyed(
  "DFLOW_API_KEY",
  DFLOW_ORDER_URLS,
  false,
);
export const JUPITER_SEARCH_UPSTREAM = keyed(
  "JUPITER_API_KEY",
  JUPITER_SEARCH_URLS,
  true,
);

export type Env = Record<string, string | undefined>;

// A route's query check: the query string to send upstream, rebuilt from the
// parameters the route allows, or the reason to refuse the request.
export type QueryCheck =
  | { ok: true; search: string }
  | { ok: false; msg: string };
export type QueryValidator = (
  params: URLSearchParams,
  env: Env,
) => Promise<QueryCheck>;

// One route handler: the upstream it forwards to, the check every query
// passes before the key is attached, optionally a per-caller limit, and
// optionally the `cache-control` its JSON 200 carries, so the platform's
// cache can share it; an error is never cached. The validators and limits
// live in lib/server/proxyQuery.ts, apart from this module, which
// next.config.ts imports.
export type ProxyRoute = {
  upstream: KeyedUpstream;
  validate: QueryValidator;
  limiter?: ClientLimiter;
  cacheControl?: string;
};

// The key, or null when unset. Throws on an unresolved reference, naming the
// variable and never its value.
export function serverKey(name: string, env: Env = process.env): string | null {
  const value = env[name]?.trim();
  if (!value) return null;
  if (OP_REFERENCE.test(value)) {
    throw new Error(
      `${name} holds an unresolved 1Password reference; run the frontend under op run (make frontend)`,
    );
  }
  return value;
}

// Response headers passed back to the browser. The rate-limit pair feeds
// lib/dflow/rateLimitBudget.ts, which reads them when it can see them; a
// same-origin route makes them visible, where the cross-origin call hid them.
// The content type is not among them: every response is JSON (see `forward`).
const FORWARDED_HEADERS = [
  "retry-after",
  "x-ratelimit-limit",
  "x-ratelimit-remaining",
  "x-ratelimit-reset",
];

const JSON_TYPE = /^application\/json\b/i;
const NULL_BODY_STATUSES = new Set([204, 205, 304]);

// A failure of the proxy's own: a `{ msg }` body, the shape DFlow's errors
// take.
export const fail = (
  status: number,
  msg: string,
  headers: Record<string, string> = {},
): Response =>
  Response.json(
    { msg },
    { status, headers: { ...headers, "x-content-type-options": "nosniff" } },
  );

// Forward a GET to the upstream with the key when one is set, after the
// route's query check: the query sent upstream is the one the check rebuilt,
// never the caller's raw string, and a refused query is a 400 that never
// reaches the upstream. The upstream's status and JSON body pass through as
// they are, so a 429 or an API error reaches the caller exactly as a direct
// call would.
//
// Served on the app's own origin, so the response is always JSON with
// nosniff: a non-JSON upstream body (an edge or error page) is replaced by a
// `{ msg }` under the same status rather than served as whatever type it
// claims. A browser request from another site (`Sec-Fetch-Site` other than
// same-origin) is refused, so no other page can spend the key through its
// visitors' browsers; a non-browser client omits the header and is not
// stopped by this. What bounds that client is the route's limiter, when it
// has one: a caller over its person bucket or its address's room bucket gets
// a 429 with `retry-after` (the longer of the two waits) before its query is
// checked or the key read. HEAD, which Next answers through the GET
// handler, is refused too, since it would spend quota for nothing.
export async function forward(
  route: ProxyRoute,
  req: Request,
  env: Env = process.env,
): Promise<Response> {
  if (req.method !== "GET") return fail(405, "Only GET is proxied");
  const site = req.headers.get("sec-fetch-site");
  if (site !== null && site !== "same-origin") {
    return fail(403, "Cross-site requests are not proxied");
  }

  const wait = route.limiter?.take(req) ?? null;
  if (wait !== null) {
    return fail(429, `Too many requests; retry in ${wait}s`, {
      "retry-after": String(wait),
    });
  }

  const { upstream } = route;
  const check = await route.validate(new URL(req.url).searchParams, env);
  if (!check.ok) return fail(400, check.msg);

  let key: string | null;
  try {
    key = serverKey(upstream.keyVar, env);
  } catch (e) {
    return fail(500, e instanceof Error ? e.message : String(e));
  }

  const target = key ? upstream.keyedUrl : upstream.keylessUrl;
  if (target === null) {
    return fail(
      500,
      `${upstream.keyVar} is unset, and this route forwards only with it`,
    );
  }
  const url = new URL(target);
  url.search = check.search;
  const headers: Record<string, string> = { accept: "application/json" };
  if (key) headers["x-api-key"] = key;

  // A redirect is refused rather than followed: fetch would re-send the
  // custom key header to whatever host the redirect names, and neither API
  // redirects a JSON call.
  let res: Response;
  try {
    res = await fetch(url, { headers, redirect: "error", signal: req.signal });
  } catch {
    return unreachable(url.hostname);
  }
  return relay(res, url.hostname, route.cacheControl);
}

// The 502 for an upstream that could not be reached, naming its host only.
export const unreachable = (host: string): Response =>
  fail(502, `Network error or refused redirect reaching ${host}`);

// The upstream's answer as the route's own: its status and JSON body as they
// are, the `FORWARDED_HEADERS` it sent, always JSON with nosniff. `host`
// names the upstream in a replaced body, never its URL. `cacheControl`, when
// given, is set on a passed-through JSON 200 only.
export async function relay(
  res: Response,
  host: string,
  cacheControl?: string,
): Promise<Response> {
  const out = new Headers({
    "content-type": "application/json",
    "x-content-type-options": "nosniff",
  });
  for (const name of FORWARDED_HEADERS) {
    const value = res.headers.get(name);
    if (value !== null) out.set(name, value);
  }
  // A status that cannot carry a body (204, 304, …) passes through bodiless.
  if (NULL_BODY_STATUSES.has(res.status)) {
    await res.body?.cancel().catch(() => {});
    return new Response(null, { status: res.status, headers: out });
  }
  if (!JSON_TYPE.test(res.headers.get("content-type") ?? "")) {
    // Best-effort: a stream that already errored rejects the cancel. A 2xx
    // becomes a 502, so a caller checking `res.ok` never parses the `{ msg }`
    // as a result; an error status is kept, so a 429 still reads as one.
    await res.body?.cancel().catch(() => {});
    return new Response(
      JSON.stringify({
        msg: `${host} answered ${res.status} with a non-JSON body`,
      }),
      { status: res.ok ? 502 : res.status, headers: out },
    );
  }
  if (cacheControl && res.status === 200) {
    out.set("cache-control", cacheControl);
  }
  return new Response(res.body, { status: res.status, headers: out });
}

// The browser-side URL overrides lib/env.ts honours ahead of either DFlow
// endpoint.
const DFLOW_URL_OVERRIDES = [
  "NEXT_PUBLIC_DFLOW_QUOTE_URL",
  "NEXT_PUBLIC_DFLOW_ORDER_URL",
];

export type DflowEndpoint = "production" | "dev";

// Which DFlow endpoint the build serves, chosen explicitly by the server-only
// DFLOW_ENDPOINT rather than inferred from the key, so a missing key can never
// quietly turn a production build into a dev one. "production" is DFlow's
// keyed Trade API through the route handlers and requires DFLOW_API_KEY;
// "dev" is the keyless developer endpoint, called by the browser directly.
// Unset means dev, except in a production build (NODE_ENV=production, which
// `next build` and `next start` set) on the mainnet cluster, which must name
// its endpoint. Throws on any of these, failing the build or dev start.
export function dflowEndpoint(env: Env = process.env): DflowEndpoint {
  // Read under every selection, so an unresolved reference fails at startup
  // even where the key goes unused.
  const key = serverKey(DFLOW_QUOTE_UPSTREAM.keyVar, env);
  const selected = env.DFLOW_ENDPOINT?.trim();
  if (!selected) {
    if (mainnetBuild(env)) {
      throw new Error(
        "DFLOW_ENDPOINT is unset in a mainnet production build; set it to production (with DFLOW_API_KEY) or dev",
      );
    }
    return "dev";
  }
  if (selected === "dev") return "dev";
  if (selected !== "production") {
    throw new Error(
      `DFLOW_ENDPOINT must be production or dev, not ${JSON.stringify(selected)}`,
    );
  }
  if (key === null) {
    throw new Error(
      `DFLOW_ENDPOINT=production requires ${DFLOW_QUOTE_UPSTREAM.keyVar} at build time`,
    );
  }
  const overrides = DFLOW_URL_OVERRIDES.filter((name) => env[name]?.trim());
  if (overrides.length > 0) {
    throw new Error(
      `DFLOW_ENDPOINT=production refuses ${overrides.join(" and ")}, which would bypass the keyed route; unset them, or set DFLOW_ENDPOINT=dev`,
    );
  }
  return "production";
}

// A production build (NODE_ENV=production, which `next build` and
// `next start` set) on the mainnet cluster.
const mainnetBuild = (env: Env): boolean =>
  env.NODE_ENV === "production" &&
  env.NEXT_PUBLIC_CLUSTER?.trim() !== "localnet";

// The browser-side override lib/env.ts honours ahead of Jupiter's route.
const JUPITER_URL_OVERRIDE = "NEXT_PUBLIC_JUPITER_SEARCH_URL";

// Whether the browser calls Jupiter through the keyed route: whenever
// JUPITER_API_KEY is set. A mainnet production build with the key refuses
// the URL override, which would bypass the route and its limit; a local or
// staging build keeps it. Throws on that and on an unresolved reference.
export function jupiterKeyed(env: Env = process.env): boolean {
  const keyed = serverKey(JUPITER_SEARCH_UPSTREAM.keyVar, env) !== null;
  if (keyed && mainnetBuild(env) && env[JUPITER_URL_OVERRIDE]?.trim()) {
    throw new Error(
      `${JUPITER_SEARCH_UPSTREAM.keyVar} in a mainnet production build refuses ${JUPITER_URL_OVERRIDE}, which would bypass the keyed route; unset it`,
    );
  }
  return keyed;
}

// The keyed RPC provider behind `POST /api/rpc` (lib/server/rpcProxy.ts). The
// provider (Helius) takes its key only as an `?api-key=` query parameter, so
// each URL is the secret whole: it is read only here and by the route, and
// every message names the variable, never the value. `origin` is the site's
// production origin, sent upstream as `Origin` so the provider's domain rule
// admits the server's calls.
export const RPC_PROVIDER_URL_VAR = "RPC_PROVIDER_URL";
export const RPC_PROVIDER_WS_URL_VAR = "RPC_PROVIDER_WS_URL";
export const RPC_PROVIDER_ORIGIN_VAR = "RPC_PROVIDER_ORIGIN";

// The browser-visible pair this replaces, refused at build time: either one
// would put the key in the bundle.
const RETIRED_RPC_VARS: Record<string, string> = {
  NEXT_PUBLIC_PRIMARY_RPC_URL: RPC_PROVIDER_URL_VAR,
  NEXT_PUBLIC_PRIMARY_WS_URL: RPC_PROVIDER_WS_URL_VAR,
};

export type RpcProvider = { url: URL; wsUrl: URL; origin: string };

// The URL in `value`, or a throw naming `name` (never the value) when it does
// not parse or its scheme is not one of `schemes`.
export const parsed = (name: string, value: string, schemes: string[]): URL => {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error(`${name} is not a URL`);
  }
  if (!schemes.includes(url.protocol)) {
    throw new Error(`${name} must be a ${schemes.join(" or ")} URL`);
  }
  return url;
};

// The provider, or null when neither URL is set. Throws on one URL alone, on
// the pair without the origin, on an unresolved reference and on a value that
// does not parse, naming the variable and never its value.
export function rpcProvider(env: Env = process.env): RpcProvider | null {
  const url = serverKey(RPC_PROVIDER_URL_VAR, env);
  const wsUrl = serverKey(RPC_PROVIDER_WS_URL_VAR, env);
  if (url === null && wsUrl === null) return null;
  if (url === null || wsUrl === null) {
    throw new Error(
      `Set ${RPC_PROVIDER_URL_VAR} and ${RPC_PROVIDER_WS_URL_VAR} together, or neither`,
    );
  }
  const origin = serverKey(RPC_PROVIDER_ORIGIN_VAR, env);
  if (origin === null) {
    throw new Error(
      `${RPC_PROVIDER_URL_VAR} requires ${RPC_PROVIDER_ORIGIN_VAR}, the site's origin sent upstream`,
    );
  }
  return {
    url: parsed(RPC_PROVIDER_URL_VAR, url, ["https:", "http:"]),
    wsUrl: parsed(RPC_PROVIDER_WS_URL_VAR, wsUrl, ["wss:", "ws:"]),
    origin: parsed(RPC_PROVIDER_ORIGIN_VAR, origin, ["https:", "http:"]).origin,
  };
}

// The keyed websocket relay's switch, `GET /api/rpc/ws` (lib/server/rpcRelay.ts):
// on only when `RPC_RELAY` is "1", so the relay ships dormant and is turned on
// in the host's environment alone. It relays the provider's websocket, so it
// needs the provider; on without one is refused.
export const RPC_RELAY_VAR = "RPC_RELAY";

export function relayEnabled(env: Env = process.env): boolean {
  const value = env[RPC_RELAY_VAR]?.trim();
  if (!value) return false;
  if (value !== "1") {
    throw new Error(`${RPC_RELAY_VAR} must be 1 or unset`);
  }
  if (rpcProvider(env) === null) {
    throw new Error(
      `${RPC_RELAY_VAR}=1 requires ${RPC_PROVIDER_URL_VAR} and ${RPC_PROVIDER_WS_URL_VAR}`,
    );
  }
  return true;
}

// The build-time switches next.config.ts bakes into the browser bundle: "1"
// when the browser should call the keyed route, "" when it should keep calling
// the public endpoint directly. DFlow's follows `dflowEndpoint`, Jupiter's
// `jupiterKeyed`, the RPC's the provider pair. Keyless traffic stays in the
// browser on purpose: through the proxy every user would share the server's
// one IP and its one per-IP quota. Throws (failing the build or dev start) on
// an unresolved reference, a refused DFlow selection or Jupiter override, a
// refused provider configuration or a retired browser-visible RPC variable,
// and logs each upstream's mode by hostname on every config load (Next loads
// the config more than once).
export function proxyFlags(env: Env = process.env): {
  NEXT_PUBLIC_DFLOW_PROXY: string;
  NEXT_PUBLIC_JUPITER_PROXY: string;
  NEXT_PUBLIC_RPC_PROXY: string;
  NEXT_PUBLIC_RPC_RELAY: string;
} {
  for (const [name, replacement] of Object.entries(RETIRED_RPC_VARS)) {
    if (env[name]?.trim()) {
      throw new Error(
        `${name} is retired: it shipped the provider's key in the browser bundle. Unset it and set the server-only ${replacement} instead`,
      );
    }
  }
  const provider = rpcProvider(env);
  const relay = relayEnabled(env);
  console.log(
    provider
      ? `RPC: keyed, via the route handler to ${provider.url.hostname}`
      : "RPC: no keyed provider, browser direct to the public endpoint",
  );
  if (provider) {
    console.log(
      relay
        ? `RPC subscriptions: keyed, via the relay to ${provider.wsUrl.hostname}`
        : "RPC subscriptions: relay off, browser direct to the public websocket",
    );
  }
  const flag = (label: string, urls: UpstreamUrls, keyed: boolean): string => {
    const host = new URL(keyed ? urls.keyed : urls.keyless).hostname;
    console.log(
      `${label}: ${keyed ? `keyed, via the route handler to ${host}` : `keyless, browser direct to ${host}`}`,
    );
    return keyed ? "1" : "";
  };
  return {
    NEXT_PUBLIC_DFLOW_PROXY: flag(
      "DFlow",
      DFLOW_QUOTE_URLS,
      dflowEndpoint(env) === "production",
    ),
    NEXT_PUBLIC_JUPITER_PROXY: flag(
      "Jupiter",
      JUPITER_SEARCH_URLS,
      jupiterKeyed(env),
    ),
    NEXT_PUBLIC_RPC_PROXY: provider ? "1" : "",
    NEXT_PUBLIC_RPC_RELAY: relay ? "1" : "",
  };
}
