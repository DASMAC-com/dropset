// Server-only: the keyed websocket relay, `GET /api/rpc/ws`
// (app/api/rpc/ws/route.ts). The provider's websocket URL carries its key, as
// its HTTP URL does (lib/server/rpcProxy.ts), so the browser opens a socket on
// its own origin and the server opens one upstream socket per browser socket,
// relaying between them. The relay is dormant until `RPC_RELAY` is set
// (`relayEnabled` in lib/server/apiProxy.ts). The upstream URL is the secret:
// nothing here logs it or puts it in a close reason; only its hostname is
// named.

import { dropsetProgramAddress } from "@dropset/sdk";
import WebSocket from "ws";
import {
  RPC_RELAY_LIFETIME_MS,
  RPC_RELAY_MAX_SOCKETS_DEFAULT,
  RPC_RELAY_MESSAGE_LIMIT,
  RPC_RELAY_PING_MS,
  RPC_RELAY_SOCKETS_PER_PERSON,
  RPC_RELAY_SOCKETS_PER_ROOM,
  RPC_RELAY_UPGRADE_LIMIT,
  RPC_RELAY_UPSTREAM_OPEN_MS,
} from "../data/timings";
import {
  type Env,
  fail,
  type RpcProvider,
  relayEnabled,
  rpcProvider,
} from "./apiProxy";
import {
  type ClientLimiter,
  clientLimiter,
  type SocketSlots,
  socketSlots,
  tokenBuckets,
} from "./clientLimit";

// The browser may only subscribe and unsubscribe, in the shapes the app's two
// subscribers send: the market feed's account subscription (base64) and the
// trades tape's log subscription, which mentions the Dropset program alone.
// Every read goes through the HTTP route, which meters it. A log filter of
// "all", or one naming a busy program, would stream far more than the app
// needs at the key's cost, so the filter is pinned.
export const RELAY_SUBSCRIBE_METHODS = new Set([
  "accountSubscribe",
  "logsSubscribe",
]);
export const RELAY_UNSUBSCRIBE_METHODS = new Set([
  "accountUnsubscribe",
  "logsUnsubscribe",
]);
export const RELAY_MAX_SUBSCRIPTIONS = 4;
// A subscribe call is a few hundred bytes; anything near this is not the
// app's.
export const RELAY_MESSAGE_MAX_BYTES = 4 * 1024;
export const RPC_RELAY_MAX_SOCKETS_VAR = "RPC_RELAY_MAX_SOCKETS";

// Close codes sent to the browser. A refused message is a policy violation;
// anything upstream is the server's error, whatever the provider said, so its
// own reason (which this code does not control) never reaches the browser.
export const CLOSE_NORMAL = 1000;
export const CLOSE_GOING_AWAY = 1001;
export const CLOSE_REFUSED = 1008;
export const CLOSE_UPSTREAM = 1011;

// The part of a `ws` socket the relay uses, so a test can stand one in.
export type RelaySocket = {
  readonly readyState: number;
  send: (data: string) => void;
  close: (code?: number, reason?: string) => void;
  ping?: () => void;
  on(event: "open", listener: () => void): unknown;
  on(
    event: "message",
    listener: (
      data: Buffer | ArrayBuffer | Buffer[],
      isBinary: boolean,
    ) => void,
  ): unknown;
  on(event: "close", listener: () => void): unknown;
  on(event: "error", listener: (error: Error) => void): unknown;
};

export type RelayDeps = {
  env?: Env;
  slots?: SocketSlots;
  upgrades?: ClientLimiter;
  // Upgrades the request and runs `handler` on the browser's socket; on
  // Vercel, `upgradeWebSocket` from @vercel/functions, which rejects when the
  // handler throws.
  upgrade: (handler: (browser: RelaySocket) => void) => Promise<Response>;
  connect?: (provider: RpcProvider) => RelaySocket;
  log?: (line: string) => void;
  pingMs?: number;
  openMs?: number;
  lifetimeMs?: number;
};

const maxSockets = (env: Env): number => {
  const raw = env[RPC_RELAY_MAX_SOCKETS_VAR]?.trim();
  if (!raw) return RPC_RELAY_MAX_SOCKETS_DEFAULT;
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 1) {
    throw new Error(`${RPC_RELAY_MAX_SOCKETS_VAR} must be a positive integer`);
  }
  return n;
};

// One instance's slots and upgrade buckets, made on first use so
// `RPC_RELAY_MAX_SOCKETS` is read from the running environment.
let instanceSlots: SocketSlots | undefined;
const defaultSlots = (env: Env): SocketSlots => {
  instanceSlots ??= socketSlots({
    person: RPC_RELAY_SOCKETS_PER_PERSON,
    room: RPC_RELAY_SOCKETS_PER_ROOM,
    instance: maxSockets(env),
  });
  return instanceSlots;
};
const UPGRADES = clientLimiter(RPC_RELAY_UPGRADE_LIMIT);

// The upstream socket, sending the site's origin so the provider's domain
// rule admits it. A redirect is refused, as the HTTP route refuses one.
const connectProvider = (provider: RpcProvider): RelaySocket =>
  new WebSocket(provider.wsUrl, {
    origin: provider.origin,
    followRedirects: false,
  });

// The cluster whose Dropset program a log subscription may mention, as the
// browser's build reads it (lib/env.ts).
const programFor = (env: Env): string =>
  dropsetProgramAddress(
    env.NEXT_PUBLIC_CLUSTER?.trim() === "localnet" ? "localnet" : "mainnet",
  );

// Upgrade a browser socket and relay it to the keyed provider, after the
// checks in order: the relay on (404, as an unknown route); GET only (405);
// a provider configured (500); the handshake's `Origin` the site's own (403);
// the caller's person and room upgrade buckets (429 with `retry-after`, see
// lib/server/clientLimit.ts); a socket slot free for the caller's person,
// its room and the instance (429, `socketSlots`). Only then does the upgrade
// run and the upstream socket open. A runtime that cannot upgrade (a local
// `next dev`) answers 503. The browser cannot read any of these statuses: to
// it each is one failed socket, and the market feed polls after three.
export async function relayRpc(
  req: Request,
  deps: RelayDeps,
): Promise<Response> {
  const env = deps.env ?? process.env;
  const log = deps.log ?? console.warn;
  let provider: RpcProvider | null;
  let slots: SocketSlots;
  try {
    if (!relayEnabled(env)) return fail(404, "Not found");
    provider = rpcProvider(env);
    slots = deps.slots ?? defaultSlots(env);
  } catch (e) {
    return fail(500, e instanceof Error ? e.message : String(e));
  }
  if (req.method !== "GET") {
    return fail(405, "Only GET is relayed", { allow: "GET" });
  }
  if (provider === null) {
    return fail(500, "The keyed RPC provider is not configured");
  }
  if (req.headers.get("origin") !== provider.origin) {
    return fail(403, "Cross-site sockets are not relayed");
  }
  const wait = (deps.upgrades ?? UPGRADES).take(req);
  if (wait !== null) {
    return fail(429, `Too many sockets opened; retry in ${wait}s`, {
      "retry-after": String(wait),
    });
  }
  const claimed = slots.claim(req);
  if (typeof claimed === "string") {
    return fail(429, `Too many open sockets for this ${claimed}`);
  }
  const release = claimed;

  const live = { provider, program: programFor(env), release, log, deps };
  try {
    return await deps.upgrade((browser) => bridge(browser, live));
  } catch {
    release();
    return fail(503, "Socket upgrade is unavailable here");
  }
}

type Live = {
  provider: RpcProvider;
  program: string;
  release: () => void;
  log: (line: string) => void;
  deps: RelayDeps;
};

type Id = string | number;
type Call =
  | { kind: "ping" }
  | { kind: "subscribe"; method: string; id: Id; params: unknown[] }
  | {
      kind: "unsubscribe";
      method: string;
      id: Id;
      params: unknown[];
      subscription: Id;
    };

// A socket message's text; the upgrade spike (lib/server/wsSpike.ts) shares it.
export const text = (data: Buffer | ArrayBuffer | Buffer[]): string =>
  Array.isArray(data)
    ? Buffer.concat(data).toString("utf8")
    : Buffer.from(data as ArrayBuffer).toString("utf8");

const byteLength = (data: Buffer | ArrayBuffer | Buffer[]): number =>
  Array.isArray(data)
    ? data.reduce((n, b) => n + b.byteLength, 0)
    : data.byteLength;

const BASE58_ADDRESS = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;
const isId = (v: unknown): v is Id =>
  typeof v === "string" || (typeof v === "number" && Number.isSafeInteger(v));
const isObject = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);
// An optional config object holding only `allowed` keys, each value one the
// check accepts.
const configOk = (
  config: unknown,
  allowed: Record<string, (v: unknown) => boolean>,
): boolean =>
  config === undefined ||
  (isObject(config) &&
    Object.entries(config).every(([key, v]) => allowed[key]?.(v) === true));
const COMMITMENT = (v: unknown) =>
  v === "processed" || v === "confirmed" || v === "finalized";

// The call's params, when they take the shape the app sends.
const paramsOk = (method: string, params: unknown[], program: string) => {
  const [target, config, ...rest] = params;
  if (rest.length > 0) return false;
  if (method === "accountSubscribe") {
    return (
      typeof target === "string" &&
      BASE58_ADDRESS.test(target) &&
      configOk(config, {
        commitment: COMMITMENT,
        encoding: (v) => v === "base64",
      })
    );
  }
  if (method === "logsSubscribe") {
    return (
      isObject(target) &&
      Object.keys(target).length === 1 &&
      Array.isArray(target.mentions) &&
      target.mentions.length === 1 &&
      target.mentions[0] === program &&
      configOk(config, { commitment: COMMITMENT })
    );
  }
  // An unsubscribe names one subscription id.
  return isId(target) && config === undefined;
};

// One call the relay forwards, the client's own keepalive ping, or null. The
// ping (`{"jsonrpc":"2.0","method":"ping"}`, which @solana/kit's channel sends
// after 5 s of silence) is answered by nothing and dropped: the relay keeps
// the upstream alive itself.
const parseCall = (raw: string, program: string): Call | null => {
  let body: unknown;
  try {
    body = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!isObject(body)) return null;
  const { method, id, params, ...rest } = body;
  const { jsonrpc, ...extra } = rest;
  if (Object.keys(extra).length > 0 || jsonrpc !== "2.0") return null;
  if (method === "ping" && id === undefined && params === undefined) {
    return { kind: "ping" };
  }
  if (typeof method !== "string" || !isId(id) || !Array.isArray(params)) {
    return null;
  }
  if (!paramsOk(method, params, program)) return null;
  if (RELAY_SUBSCRIBE_METHODS.has(method)) {
    return { kind: "subscribe", method, id, params };
  }
  if (RELAY_UNSUBSCRIBE_METHODS.has(method)) {
    return {
      kind: "unsubscribe",
      method,
      id,
      params,
      subscription: params[0] as Id,
    };
  }
  return null;
};

// What a call still awaiting its reply was: a subscribe, or an unsubscribe
// with the subscription it freed (handed back if the provider refuses it).
type InFlight =
  | { kind: "subscribe" }
  | { kind: "unsubscribe"; freed: Id | null };

// Relay one browser socket to its own upstream socket. Browser to provider:
// a listed call in the app's shape, at most `RELAY_MESSAGE_MAX_BYTES`,
// re-serialized from its parse (a body naming `method` twice is judged on the
// key `JSON.parse` keeps, as the HTTP route judges one), within the socket's
// message budget and `RELAY_MAX_SUBSCRIPTIONS` live or pending subscriptions;
// a call reusing the id of one still in flight, or anything else, closes the
// pair. Provider to browser: forwarded unchanged, and read only to match each
// reply to its call by id. An unsubscribe frees its place when sent, and the
// place returns if the provider refuses it. Either side closing closes the
// other, the relay closes the pair itself at `RPC_RELAY_LIFETIME_MS`, and the
// slot is handed back once.
export function bridge(browser: RelaySocket, live: Live): void {
  const { provider, program, release, log, deps } = live;
  const host = provider.wsUrl.hostname;
  const upstream = (deps.connect ?? connectProvider)(provider);
  const inFlight = new Map<Id, InFlight>();
  const confirmed = new Set<Id>();
  const queued: string[] = [];
  const budget = tokenBuckets(RPC_RELAY_MESSAGE_LIMIT);
  let pendingSubscribes = 0;
  let closed = false;
  let ping: ReturnType<typeof setInterval> | undefined;
  let opening: ReturnType<typeof setTimeout> | undefined;
  let lifetime: ReturnType<typeof setTimeout> | undefined;

  const end = (code: number, reason: string) => {
    if (closed) return;
    closed = true;
    clearTimeout(opening);
    clearTimeout(lifetime);
    clearInterval(ping);
    release();
    if (browser.readyState <= WebSocket.OPEN) browser.close(code, reason);
    if (upstream.readyState <= WebSocket.OPEN) upstream.close();
  };
  const refuse = (reason: string) => end(CLOSE_REFUSED, reason);

  // A reply to a call in flight: a subscribe's success holds its
  // subscription id until the browser unsubscribes it; an unsubscribe's
  // failure hands back the place it freed.
  const noteReply = (raw: string) => {
    let reply: unknown;
    try {
      reply = JSON.parse(raw);
    } catch {
      return;
    }
    if (!isObject(reply) || !isId(reply.id)) return;
    const call = inFlight.get(reply.id);
    if (call === undefined) return;
    inFlight.delete(reply.id);
    const ok = reply.error === undefined && reply.result !== undefined;
    if (call.kind === "subscribe") {
      pendingSubscribes -= 1;
      if (ok && isId(reply.result)) confirmed.add(reply.result);
    } else if (!(ok && reply.result === true) && call.freed !== null) {
      confirmed.add(call.freed);
    }
  };

  opening = setTimeout(() => {
    log(`[rpc-relay] ${host} did not open its socket in time`);
    end(CLOSE_UPSTREAM, "Upstream unavailable");
  }, deps.openMs ?? RPC_RELAY_UPSTREAM_OPEN_MS);
  lifetime = setTimeout(
    () => end(CLOSE_GOING_AWAY, "Socket lifetime reached"),
    deps.lifetimeMs ?? RPC_RELAY_LIFETIME_MS,
  );

  upstream.on("open", () => {
    clearTimeout(opening);
    if (closed) return;
    for (const message of queued.splice(0)) upstream.send(message);
    ping = setInterval(
      () => upstream.ping?.(),
      deps.pingMs ?? RPC_RELAY_PING_MS,
    );
  });
  upstream.on("message", (data, isBinary) => {
    if (closed) return;
    const raw = text(data);
    if (!isBinary) noteReply(raw);
    browser.send(raw);
  });
  upstream.on("error", () => {
    if (closed) return;
    log(`[rpc-relay] the socket to ${host} failed`);
    end(CLOSE_UPSTREAM, "Upstream error");
  });
  upstream.on("close", () => end(CLOSE_UPSTREAM, "Upstream closed"));

  browser.on("message", (data, isBinary) => {
    if (closed) return;
    if (budget.take("socket") !== null) {
      refuse("Message rate exceeded");
      return;
    }
    if (isBinary || byteLength(data) > RELAY_MESSAGE_MAX_BYTES) {
      refuse("Message refused");
      return;
    }
    const call = parseCall(text(data), program);
    if (call === null) {
      refuse("Message refused");
      return;
    }
    if (call.kind === "ping") return;
    if (inFlight.has(call.id)) {
      refuse("Message refused");
      return;
    }
    if (call.kind === "subscribe") {
      if (pendingSubscribes + confirmed.size >= RELAY_MAX_SUBSCRIPTIONS) {
        refuse("Subscription limit reached");
        return;
      }
      pendingSubscribes += 1;
      inFlight.set(call.id, { kind: "subscribe" });
    } else {
      const held = confirmed.delete(call.subscription);
      inFlight.set(call.id, {
        kind: "unsubscribe",
        freed: held ? call.subscription : null,
      });
    }
    const message = JSON.stringify({
      jsonrpc: "2.0",
      id: call.id,
      method: call.method,
      params: call.params,
    });
    if (upstream.readyState === WebSocket.OPEN) upstream.send(message);
    else queued.push(message);
  });
  browser.on("error", () => end(CLOSE_UPSTREAM, "Socket error"));
  browser.on("close", () => end(CLOSE_NORMAL, ""));
}
