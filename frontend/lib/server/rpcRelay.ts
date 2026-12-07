// Server-only: the keyed websocket relay, `GET /api/rpc/ws`
// (app/api/rpc/ws/route.ts). The provider's websocket URL carries its key, as
// its HTTP URL does (lib/server/rpcProxy.ts), so the browser opens a socket on
// its own origin and the server opens one upstream socket per browser socket,
// relaying between them. The relay is dormant until `RPC_RELAY` is set
// (`relayEnabled` in lib/server/apiProxy.ts). The upstream URL is the secret:
// nothing here logs it or puts it in a close reason; only its hostname is
// named.

import WebSocket from "ws";
import {
  RPC_RELAY_MAX_SOCKETS_DEFAULT,
  RPC_RELAY_PING_MS,
  RPC_RELAY_SOCKETS_PER_PERSON,
  RPC_RELAY_SOCKETS_PER_ROOM,
} from "../data/timings";
import {
  type Env,
  fail,
  type RpcProvider,
  relayEnabled,
  rpcProvider,
} from "./apiProxy";
import { type SocketSlots, socketSlots, tokenBuckets } from "./clientLimit";

// The browser may only subscribe and unsubscribe: the market feed's account
// subscription and the trades tape's log subscription. Every read goes
// through the HTTP route, which meters it.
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
// Each socket's message budget. Besides the subscription cap, it bounds the
// calls one socket can send upstream (an unsubscribe flood included) and,
// with the open wait below, the messages queued before the upstream opens.
// A tab subscribes and unsubscribes a handful of times a minute.
export const RELAY_MESSAGE_LIMIT = { capacity: 16, refillPerSec: 0.5 };
// How long the upstream socket may take to open before the pair is closed.
export const RELAY_UPSTREAM_OPEN_MS = 10_000;
const RELAY_MAX_SOCKETS_VAR = "RPC_RELAY_MAX_SOCKETS";

// Close codes sent to the browser. A refused message is a policy violation;
// anything upstream is the server's error, whatever the provider said, so its
// own reason (which this code does not control) never reaches the browser.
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
  // Upgrades the request and runs `handler` on the browser's socket; on
  // Vercel, `upgradeWebSocket` from @vercel/functions.
  upgrade: (handler: (browser: RelaySocket) => void) => Promise<Response>;
  connect?: (provider: RpcProvider) => RelaySocket;
  log?: (line: string) => void;
  pingMs?: number;
  openMs?: number;
};

const maxSockets = (env: Env): number => {
  const raw = env[RELAY_MAX_SOCKETS_VAR]?.trim();
  if (!raw) return RPC_RELAY_MAX_SOCKETS_DEFAULT;
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 1) {
    throw new Error(`${RELAY_MAX_SOCKETS_VAR} must be a positive integer`);
  }
  return n;
};

// One instance's slots, made on first use so `RPC_RELAY_MAX_SOCKETS` is read
// from the running environment.
let instanceSlots: SocketSlots | undefined;
const defaultSlots = (env: Env): SocketSlots => {
  instanceSlots ??= socketSlots({
    person: RPC_RELAY_SOCKETS_PER_PERSON,
    room: RPC_RELAY_SOCKETS_PER_ROOM,
    instance: maxSockets(env),
  });
  return instanceSlots;
};

// The upstream socket, sending the site's origin so the provider's domain
// rule admits it. A redirect is refused, as the HTTP route refuses one.
const connectProvider = (provider: RpcProvider): RelaySocket =>
  new WebSocket(provider.wsUrl, {
    origin: provider.origin,
    followRedirects: false,
  });

// Upgrade a browser socket and relay it to the keyed provider, after the
// checks in order: the relay on (404, as an unknown route); GET only (405);
// a provider configured (500); the handshake's `Origin` the site's own (403);
// a socket slot free for the caller's person, its room and the instance (429,
// see `socketSlots` in lib/server/clientLimit.ts). Only then does the upgrade
// run and the upstream socket open. A runtime that cannot upgrade (a local
// `next dev`) answers 503, which the browser sees as a failed socket and
// meets with its poll fallback.
export async function relayRpc(
  req: Request,
  deps: RelayDeps,
): Promise<Response> {
  const env = deps.env ?? process.env;
  const log = deps.log ?? console.warn;
  let provider: RpcProvider | null;
  try {
    if (!relayEnabled(env)) return fail(404, "Not found");
    provider = rpcProvider(env);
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
  let slots: SocketSlots;
  try {
    slots = deps.slots ?? defaultSlots(env);
  } catch (e) {
    return fail(500, e instanceof Error ? e.message : String(e));
  }
  const claimed = slots.claim(req);
  if (typeof claimed === "string") {
    return fail(429, `Too many open sockets for this ${claimed}`);
  }
  const release = claimed;

  const live = { provider, release, log, deps };
  try {
    return await deps.upgrade((browser) => bridge(browser, live));
  } catch {
    release();
    return fail(503, "Socket upgrade is unavailable here");
  }
}

type Live = {
  provider: RpcProvider;
  release: () => void;
  log: (line: string) => void;
  deps: RelayDeps;
};

type Call = { method: string; id: string | number; params: unknown };

const text = (data: Buffer | ArrayBuffer | Buffer[]): string =>
  Array.isArray(data)
    ? Buffer.concat(data).toString("utf8")
    : Buffer.from(data as ArrayBuffer).toString("utf8");

const byteLength = (data: Buffer | ArrayBuffer | Buffer[]): number =>
  Array.isArray(data)
    ? data.reduce((n, b) => n + b.byteLength, 0)
    : data.byteLength;

// One JSON-RPC call on the relay's list, or null.
const parseCall = (raw: string): Call | null => {
  let body: unknown;
  try {
    body = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof body !== "object" || body === null || Array.isArray(body)) {
    return null;
  }
  const { method, id, params } = body as Record<string, unknown>;
  if (typeof method !== "string") return null;
  if (
    !RELAY_SUBSCRIBE_METHODS.has(method) &&
    !RELAY_UNSUBSCRIBE_METHODS.has(method)
  ) {
    return null;
  }
  if (typeof id !== "string" && typeof id !== "number") return null;
  return { method, id, params };
};

// Relay one browser socket to its own upstream socket. Browser to provider:
// a listed call, at most `RELAY_MESSAGE_MAX_BYTES`, re-serialized from its
// parse (a body naming `method` twice is judged on the key `JSON.parse`
// keeps, as the HTTP route judges one), within `RELAY_MAX_SUBSCRIPTIONS` live
// or pending subscriptions; anything else closes the pair. Provider to
// browser: forwarded unchanged, and read only to learn which subscribe calls
// succeeded. Either side closing closes the other, and the slot is handed
// back once.
export function bridge(browser: RelaySocket, live: Live): void {
  const { provider, release, log, deps } = live;
  const host = provider.url.hostname;
  const upstream = (deps.connect ?? connectProvider)(provider);
  const pending = new Set<string | number>();
  const confirmed = new Set<unknown>();
  const queued: string[] = [];
  const budget = tokenBuckets(RELAY_MESSAGE_LIMIT);
  let closed = false;
  let ping: ReturnType<typeof setInterval> | undefined;
  let opening: ReturnType<typeof setTimeout> | undefined;

  const end = (code: number, reason: string) => {
    if (closed) return;
    closed = true;
    clearTimeout(opening);
    clearInterval(ping);
    release();
    if (browser.readyState <= WebSocket.OPEN) browser.close(code, reason);
    if (upstream.readyState <= WebSocket.OPEN) upstream.close();
  };
  const refuse = (reason: string) => end(CLOSE_REFUSED, reason);

  // A subscribe reply: its id leaves `pending`, and on success its
  // subscription id is held until the browser unsubscribes it.
  const noteReply = (raw: string) => {
    let reply: unknown;
    try {
      reply = JSON.parse(raw);
    } catch {
      return;
    }
    if (typeof reply !== "object" || reply === null) return;
    const { id, result, error } = reply as Record<string, unknown>;
    if (
      (typeof id !== "string" && typeof id !== "number") ||
      !pending.has(id)
    ) {
      return;
    }
    pending.delete(id);
    if (error === undefined && result !== undefined) confirmed.add(result);
  };

  opening = setTimeout(() => {
    log(`[rpc-relay] ${host} did not open its socket in time`);
    end(CLOSE_UPSTREAM, "Upstream unavailable");
  }, deps.openMs ?? RELAY_UPSTREAM_OPEN_MS);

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
    const call = parseCall(text(data));
    if (call === null) {
      refuse("Message refused");
      return;
    }
    if (RELAY_SUBSCRIBE_METHODS.has(call.method)) {
      if (
        pending.has(call.id) ||
        pending.size + confirmed.size >= RELAY_MAX_SUBSCRIPTIONS
      ) {
        refuse("Subscription limit reached");
        return;
      }
      pending.add(call.id);
    } else {
      const [subscription] = Array.isArray(call.params) ? call.params : [];
      confirmed.delete(subscription);
    }
    const message = JSON.stringify({
      jsonrpc: "2.0",
      id: call.id,
      method: call.method,
      ...(call.params === undefined ? {} : { params: call.params }),
    });
    if (upstream.readyState === WebSocket.OPEN) upstream.send(message);
    else queued.push(message);
  });
  browser.on("error", () => end(CLOSE_UPSTREAM, "Socket error"));
  browser.on("close", () => end(1000, ""));
}
