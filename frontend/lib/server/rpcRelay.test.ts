import { EventEmitter } from "node:events";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  RPC_RELAY_PING_MS,
  RPC_RELAY_SOCKETS_PER_PERSON,
  RPC_RELAY_SOCKETS_PER_ROOM,
} from "../data/timings";
import type { RpcProvider } from "./apiProxy";
import { socketSlots } from "./clientLimit";
import {
  CLOSE_REFUSED,
  CLOSE_UPSTREAM,
  RELAY_MAX_SUBSCRIPTIONS,
  RELAY_MESSAGE_LIMIT,
  RELAY_MESSAGE_MAX_BYTES,
  RELAY_UPSTREAM_OPEN_MS,
  type RelayDeps,
  type RelaySocket,
  relayRpc,
} from "./rpcRelay";

// A sentinel key: no log line or close reason may ever carry it.
const KEY = "sentinel-key-6f1d2c";
const SITE = "https://dropset.test";
const ENV = {
  RPC_RELAY: "1",
  RPC_PROVIDER_URL: `https://rpc.provider.test/?api-key=${KEY}`,
  RPC_PROVIDER_WS_URL: `wss://rpc.provider.test/?api-key=${KEY}`,
  RPC_PROVIDER_ORIGIN: SITE,
};

// A socket standing in for either end: what it was sent, how it was closed,
// and hooks to play the other side.
class FakeSocket extends EventEmitter {
  readyState = 0;
  sent: string[] = [];
  closedWith: { code?: number; reason?: string } | null = null;
  pings = 0;
  send(data: string) {
    this.sent.push(data);
  }
  close(code?: number, reason?: string) {
    if (this.readyState >= 2) return;
    this.closedWith = { code, reason };
    this.readyState = 3;
    this.emit("close");
  }
  ping() {
    this.pings += 1;
  }
  open() {
    this.readyState = 1;
    this.emit("open");
  }
  deliver(message: unknown, isBinary = false) {
    const raw = typeof message === "string" ? message : JSON.stringify(message);
    this.emit("message", Buffer.from(raw), isBinary);
  }
}

const cookie = (n: number) => `ds_session=${String(n).padStart(22, "a")}`;

const handshake = (headers: Record<string, string> = {}, method = "GET") =>
  new Request("https://dropset.test/api/rpc/ws", {
    method,
    headers: { origin: SITE, "x-real-ip": "203.0.113.7", ...headers },
  });

const subscribe = (id: number, method = "accountSubscribe") => ({
  jsonrpc: "2.0",
  id,
  method,
  params: ["Market1111111111111111111111111111111111111", {}],
});

type Harness = {
  res: Response;
  browser: FakeSocket;
  upstream: FakeSocket;
  connected: RpcProvider[];
};

const harness = (overrides: Partial<RelayDeps> = {}) => {
  const slots = socketSlots({
    person: RPC_RELAY_SOCKETS_PER_PERSON,
    room: RPC_RELAY_SOCKETS_PER_ROOM,
    instance: 100,
  });
  const lines: string[] = [];
  const open = async (req = handshake()): Promise<Harness> => {
    const browser = new FakeSocket();
    browser.readyState = 1;
    const upstream = new FakeSocket();
    const connected: RpcProvider[] = [];
    const res = await relayRpc(req, {
      env: ENV,
      slots,
      log: (line) => lines.push(line),
      connect: (provider) => {
        connected.push(provider);
        return upstream as unknown as RelaySocket;
      },
      upgrade: async (handler) => {
        handler(browser as unknown as RelaySocket);
        return new Response(null, { status: 204 });
      },
      ...overrides,
    });
    return { res, browser, upstream, connected };
  };
  return { open, slots, lines };
};

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("relayRpc upgrade checks", () => {
  it("is a 404 while the relay is off, and never upgrades", async () => {
    const upgrade = vi.fn();
    const { RPC_RELAY: _, ...off } = ENV;
    const res = await relayRpc(handshake(), { env: off, upgrade });
    expect(res.status).toBe(404);
    expect(upgrade).not.toHaveBeenCalled();
  });

  it("refuses a method other than GET", async () => {
    const { open } = harness();
    const { res } = await open(handshake({}, "POST"));
    expect(res.status).toBe(405);
  });

  it.each([
    ["no Origin", { origin: "" }],
    ["a foreign Origin", { origin: "https://evil.test" }],
  ])("refuses %s with a 403 before any upstream socket", async (_, h) => {
    const upgrade = vi.fn();
    const connect = vi.fn();
    const { open } = harness({ upgrade, connect });
    const { res } = await open(handshake(h));
    expect(res.status).toBe(403);
    expect(upgrade).not.toHaveBeenCalled();
    expect(connect).not.toHaveBeenCalled();
  });

  it("caps one person's open sockets, and frees a slot on close", async () => {
    const { open } = harness();
    const held: Harness[] = [];
    for (let i = 0; i < RPC_RELAY_SOCKETS_PER_PERSON; i++) {
      held.push(await open(handshake({ cookie: cookie(1) })));
    }
    expect(held.map((h) => h.res.status)).toEqual(
      Array(RPC_RELAY_SOCKETS_PER_PERSON).fill(204),
    );
    const refused = await open(handshake({ cookie: cookie(1) }));
    expect(refused.res.status).toBe(429);
    // Another person in the same room still gets one.
    expect((await open(handshake({ cookie: cookie(2) }))).res.status).toBe(204);
    held[0]?.browser.close(1000);
    expect((await open(handshake({ cookie: cookie(1) }))).res.status).toBe(204);
  });

  it("caps a room, however many cookies it mints", async () => {
    const { open } = harness();
    for (let i = 0; i < RPC_RELAY_SOCKETS_PER_ROOM; i++) {
      const { res } = await open(handshake({ cookie: cookie(i) }));
      expect(res.status).toBe(204);
    }
    const { res } = await open(handshake({ cookie: cookie(999) }));
    expect(res.status).toBe(429);
    const elsewhere = handshake({ "x-real-ip": "198.51.100.9" });
    expect((await open(elsewhere)).res.status).toBe(204);
  });

  it("caps the instance at RPC_RELAY_MAX_SOCKETS", async () => {
    const env = { ...ENV, RPC_RELAY_MAX_SOCKETS: "2" };
    const deps = (ip: string) => ({
      env,
      connect: () => new FakeSocket() as unknown as RelaySocket,
      upgrade: async (handler: (s: RelaySocket) => void) => {
        handler(new FakeSocket() as unknown as RelaySocket);
        return new Response(null, { status: 204 });
      },
      req: handshake({ "x-real-ip": ip }),
    });
    // The default slots are the instance's own, read from `env` once.
    const statuses: number[] = [];
    for (const ip of ["192.0.2.1", "192.0.2.2", "192.0.2.3"]) {
      const { req, ...d } = deps(ip);
      statuses.push((await relayRpc(req, d)).status);
    }
    expect(statuses).toEqual([204, 204, 429]);
  });

  it("answers 503 and holds no slot where the runtime cannot upgrade", async () => {
    const { open, slots } = harness({
      upgrade: async () => {
        throw new Error("upgradeWebSocket is not available");
      },
    });
    const { res } = await open();
    expect(res.status).toBe(503);
    expect(slots.open()).toBe(0);
  });

  it("opens the upstream with the site's Origin", async () => {
    const { open } = harness();
    const { connected } = await open();
    expect(connected).toHaveLength(1);
    expect(connected[0]?.origin).toBe(SITE);
  });
});

describe("relayRpc messages", () => {
  it("forwards a listed call re-serialized, queued until the upstream opens", async () => {
    const { open } = harness();
    const { browser, upstream } = await open();
    browser.deliver(
      '{"jsonrpc":"2.0","id":1,"method":"logsUnsubscribe","method":"accountSubscribe","params":[]}',
    );
    expect(upstream.sent).toEqual([]);
    upstream.open();
    expect(upstream.sent.map((s) => JSON.parse(s).method)).toEqual([
      "accountSubscribe",
    ]);
    upstream.deliver({ jsonrpc: "2.0", id: 1, result: 42 });
    expect(browser.sent).toEqual(['{"jsonrpc":"2.0","id":1,"result":42}']);
  });

  it.each([
    ["a method off the list", { jsonrpc: "2.0", id: 1, method: "getBalance" }],
    ["a batch", [subscribe(1)]],
    ["a call with no id", { jsonrpc: "2.0", method: "accountSubscribe" }],
    ["text that is not JSON", "{"],
    [
      "an oversized message",
      { ...subscribe(1), pad: "x".repeat(RELAY_MESSAGE_MAX_BYTES) },
    ],
  ])("closes the socket on %s", async (_, message) => {
    const { open, slots } = harness();
    const { browser, upstream } = await open();
    upstream.open();
    browser.deliver(message);
    expect(browser.closedWith?.code).toBe(CLOSE_REFUSED);
    expect(upstream.readyState).toBe(3);
    expect(upstream.sent).toEqual([]);
    expect(slots.open()).toBe(0);
  });

  it("closes the socket on a binary frame", async () => {
    const { open } = harness();
    const { browser, upstream } = await open();
    upstream.open();
    browser.deliver(subscribe(1), true);
    expect(browser.closedWith?.code).toBe(CLOSE_REFUSED);
  });

  it("caps live subscriptions, counting an unsubscribe and a refused subscribe", async () => {
    const { open } = harness();
    const { browser, upstream } = await open();
    upstream.open();
    for (let id = 1; id <= RELAY_MAX_SUBSCRIPTIONS; id++) {
      browser.deliver(
        subscribe(id, id % 2 ? "accountSubscribe" : "logsSubscribe"),
      );
    }
    // One is confirmed, one refused upstream: the refused one frees its place.
    upstream.deliver({ jsonrpc: "2.0", id: 1, result: 7 });
    upstream.deliver({ jsonrpc: "2.0", id: 2, error: { code: -32602 } });
    browser.deliver(subscribe(5));
    // Unsubscribing the confirmed one frees another.
    browser.deliver({
      jsonrpc: "2.0",
      id: 6,
      method: "accountUnsubscribe",
      params: [7],
    });
    browser.deliver(subscribe(7));
    expect(browser.closedWith).toBeNull();
    // An unsubscribe naming no live subscription frees nothing.
    browser.deliver({
      jsonrpc: "2.0",
      id: 8,
      method: "logsUnsubscribe",
      params: [99],
    });
    browser.deliver(subscribe(9));
    expect(browser.closedWith?.code).toBe(CLOSE_REFUSED);
    expect(browser.closedWith?.reason).toBe("Subscription limit reached");
  });

  it("closes a socket past its message budget", async () => {
    const { open } = harness();
    const { browser, upstream } = await open();
    upstream.open();
    const unsubscribe = {
      jsonrpc: "2.0",
      id: 1,
      method: "logsUnsubscribe",
      params: [1],
    };
    for (let i = 0; i < RELAY_MESSAGE_LIMIT.capacity; i++)
      browser.deliver(unsubscribe);
    expect(browser.closedWith).toBeNull();
    browser.deliver(unsubscribe);
    expect(browser.closedWith?.reason).toBe("Message rate exceeded");
  });
});

describe("relayRpc lifetime", () => {
  it("pings the upstream every RPC_RELAY_PING_MS while open", async () => {
    const { open } = harness();
    const { browser, upstream } = await open();
    upstream.open();
    await vi.advanceTimersByTimeAsync(RPC_RELAY_PING_MS * 3);
    expect(upstream.pings).toBe(3);
    browser.close(1000);
    await vi.advanceTimersByTimeAsync(RPC_RELAY_PING_MS * 3);
    expect(upstream.pings).toBe(3);
  });

  it("closes the upstream when the browser closes, and frees the slot", async () => {
    const { open, slots } = harness();
    const { browser, upstream } = await open();
    upstream.open();
    expect(slots.open()).toBe(1);
    browser.close(1000);
    expect(upstream.readyState).toBe(3);
    expect(slots.open()).toBe(0);
  });

  it("closes the browser when the upstream closes or fails", async () => {
    const { open } = harness();
    const a = await open();
    a.upstream.open();
    a.upstream.close(4000, `bye ${KEY}`);
    expect(a.browser.closedWith).toEqual({
      code: CLOSE_UPSTREAM,
      reason: "Upstream closed",
    });
    const b = await open();
    b.upstream.emit(
      "error",
      new Error(`connect ECONNREFUSED ${ENV.RPC_PROVIDER_WS_URL}`),
    );
    expect(b.browser.closedWith?.code).toBe(CLOSE_UPSTREAM);
  });

  it("gives up on an upstream that never opens", async () => {
    const { open } = harness();
    const { browser } = await open();
    await vi.advanceTimersByTimeAsync(RELAY_UPSTREAM_OPEN_MS);
    expect(browser.closedWith?.reason).toBe("Upstream unavailable");
  });

  it("never puts the key in a log line or a close reason", async () => {
    const { open, lines } = harness();
    const reasons: string[] = [];
    const a = await open();
    a.upstream.emit("error", new Error(`failed ${ENV.RPC_PROVIDER_WS_URL}`));
    const b = await open();
    await vi.advanceTimersByTimeAsync(RELAY_UPSTREAM_OPEN_MS);
    const c = await open();
    c.upstream.open();
    c.browser.deliver({ jsonrpc: "2.0", id: 1, method: "getBalance" });
    for (const h of [a, b, c]) reasons.push(h.browser.closedWith?.reason ?? "");
    expect(lines.length).toBeGreaterThan(0);
    expect(lines.join("\n")).toContain("rpc.provider.test");
    expect([...lines, ...reasons].join("\n")).not.toContain(KEY);
    for (const res of [a.res, b.res, c.res]) {
      expect(await res.text()).not.toContain(KEY);
    }
  });
});
