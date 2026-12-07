import { EventEmitter } from "node:events";
import { dropsetProgramAddress } from "@dropset/sdk";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  RPC_RELAY_LIFETIME_MS,
  RPC_RELAY_MESSAGE_LIMIT,
  RPC_RELAY_PING_MS,
  RPC_RELAY_SOCKETS_PER_PERSON,
  RPC_RELAY_SOCKETS_PER_ROOM,
  RPC_RELAY_UPGRADE_LIMIT,
  RPC_RELAY_UPSTREAM_OPEN_MS,
} from "../data/timings";
import type { RpcProvider } from "./apiProxy";
import { clientLimiter, socketSlots } from "./clientLimit";
import {
  CLOSE_GOING_AWAY,
  CLOSE_REFUSED,
  CLOSE_UPSTREAM,
  RELAY_MAX_SUBSCRIPTIONS,
  RELAY_MESSAGE_MAX_BYTES,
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
  RPC_PROVIDER_WS_URL: `wss://ws.provider.test/?api-key=${KEY}`,
  RPC_PROVIDER_ORIGIN: SITE,
};
const MARKET = "Market1111111111111111111111111111111111111";
const PROGRAM = dropsetProgramAddress("mainnet");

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
    const raw =
      typeof message === "string" ? message : JSON.stringify(message);
    this.emit("message", Buffer.from(raw), isBinary);
  }
}

const cookie = (n: number) => `ds_session=${String(n).padStart(22, "a")}`;

const handshake = (headers: Record<string, string> = {}, method = "GET") =>
  new Request("https://dropset.test/api/rpc/ws", {
    method,
    headers: { origin: SITE, "x-real-ip": "203.0.113.7", ...headers },
  });

// The app's own two subscriptions, in the shapes the market feed and the
// trades tape send.
const accountSubscribe = (id: number) => ({
  jsonrpc: "2.0",
  id,
  method: "accountSubscribe",
  params: [MARKET, { commitment: "finalized", encoding: "base64" }],
});
const logsSubscribe = (id: number) => ({
  jsonrpc: "2.0",
  id,
  method: "logsSubscribe",
  params: [{ mentions: [PROGRAM] }, { commitment: "finalized" }],
});
const unsubscribe = (id: number, subscription: number) => ({
  jsonrpc: "2.0",
  id,
  method: "accountUnsubscribe",
  params: [subscription],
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
  const upgrades = clientLimiter(RPC_RELAY_UPGRADE_LIMIT);
  const open = async (req = handshake()): Promise<Harness> => {
    const browser = new FakeSocket();
    browser.readyState = 1;
    const upstream = new FakeSocket();
    const connected: RpcProvider[] = [];
    const res = await relayRpc(req, {
      env: ENV,
      slots,
      upgrades,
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
  // A socket already open both ways.
  const live = async () => {
    const h = await open();
    h.upstream.open();
    return h;
  };
  return { open, live, slots, lines };
};

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  vi.resetModules();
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
    expect(refused.connected).toEqual([]);
    // Another person in the same room still gets one.
    expect((await open(handshake({ cookie: cookie(2) }))).res.status).toBe(204);
    held[0]?.browser.close(1000);
    expect((await open(handshake({ cookie: cookie(1) }))).res.status).toBe(204);
  });

  it("caps a room, however many cookies it mints", async () => {
    const upgrades = clientLimiter({
      person: RPC_RELAY_UPGRADE_LIMIT.person,
      room: { capacity: 1_000, refillPerSec: 0 },
    });
    const { open } = harness({ upgrades });
    for (let i = 0; i < RPC_RELAY_SOCKETS_PER_ROOM; i++) {
      const { res } = await open(handshake({ cookie: cookie(i) }));
      expect(res.status).toBe(204);
    }
    const refused = await open(handshake({ cookie: cookie(999) }));
    expect(refused.res.status).toBe(429);
    expect(refused.connected).toEqual([]);
    const elsewhere = handshake({ "x-real-ip": "198.51.100.9" });
    expect((await open(elsewhere)).res.status).toBe(204);
  });

  it("rate limits upgrades, with retry-after, before taking a slot", async () => {
    const { open, slots } = harness();
    for (let i = 0; i < RPC_RELAY_UPGRADE_LIMIT.person.capacity; i++) {
      const h = await open();
      expect(h.res.status).toBe(204);
      h.browser.close(1000);
    }
    const refused = await open();
    expect(refused.res.status).toBe(429);
    expect(refused.res.headers.get("retry-after")).toBe("10");
    expect(refused.connected).toEqual([]);
    expect(slots.open()).toBe(0);
  });

  it("caps the instance at RPC_RELAY_MAX_SOCKETS, read once per instance", async () => {
    // A fresh module, so the instance's slots are made from this env.
    vi.resetModules();
    const { relayRpc: fresh } = await import("./rpcRelay");
    const env = { ...ENV, RPC_RELAY_MAX_SOCKETS: "2" };
    const statuses: number[] = [];
    for (const ip of ["192.0.2.1", "192.0.2.2", "192.0.2.3"]) {
      const res = await fresh(handshake({ "x-real-ip": ip }), {
        env,
        connect: () => new FakeSocket() as unknown as RelaySocket,
        upgrade: async (handler) => {
          handler(new FakeSocket() as unknown as RelaySocket);
          return new Response(null, { status: 204 });
        },
      });
      statuses.push(res.status);
    }
    expect(statuses).toEqual([204, 204, 429]);
  });

  it("answers 500 on a malformed RPC_RELAY_MAX_SOCKETS", async () => {
    vi.resetModules();
    const { relayRpc: fresh } = await import("./rpcRelay");
    const res = await fresh(handshake(), {
      env: { ...ENV, RPC_RELAY_MAX_SOCKETS: "lots" },
      upgrade: vi.fn(),
    });
    expect(res.status).toBe(500);
    expect(await res.text()).toContain("RPC_RELAY_MAX_SOCKETS");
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

  it("hands the slot back when the handler throws", async () => {
    // As upgradeWebSocket does on a handler throw: close 1011, then rethrow.
    const { open, slots } = harness({
      connect: () => {
        throw new Error("bad upstream");
      },
      upgrade: async (handler) => {
        const browser = new FakeSocket();
        try {
          handler(browser as unknown as RelaySocket);
        } catch (err) {
          browser.close(1011, "WebSocket handler failed");
          throw err;
        }
        return new Response(null, { status: 204 });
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
      `{"jsonrpc":"2.0","id":1,"method":"logsUnsubscribe","method":"accountSubscribe","params":["${MARKET}",{"encoding":"base64"}]}`,
    );
    expect(upstream.sent).toEqual([]);
    upstream.open();
    expect(upstream.sent.map((s) => JSON.parse(s))).toEqual([
      {
        jsonrpc: "2.0",
        id: 1,
        method: "accountSubscribe",
        params: [MARKET, { encoding: "base64" }],
      },
    ]);
    upstream.deliver({ jsonrpc: "2.0", id: 1, result: 42 });
    expect(browser.sent).toEqual(['{"jsonrpc":"2.0","id":1,"result":42}']);
  });

  it("forwards both of the app's subscriptions", async () => {
    const { live } = harness();
    const { browser, upstream } = await live();
    browser.deliver(accountSubscribe(1));
    browser.deliver(logsSubscribe(2));
    expect(browser.closedWith).toBeNull();
    expect(upstream.sent.map((s) => JSON.parse(s).method)).toEqual([
      "accountSubscribe",
      "logsSubscribe",
    ]);
  });

  it("drops the client's keepalive ping without forwarding it", async () => {
    const { live } = harness();
    const { browser, upstream } = await live();
    for (let i = 0; i < 3; i++) {
      browser.deliver({ jsonrpc: "2.0", method: "ping" });
      await vi.advanceTimersByTimeAsync(5_000);
    }
    expect(browser.closedWith).toBeNull();
    expect(upstream.sent).toEqual([]);
  });

  it.each([
    [
      "a method off the list",
      { jsonrpc: "2.0", id: 1, method: "getBalance", params: [] },
    ],
    ["a batch", [accountSubscribe(1)]],
    ["a call with no id", { ...accountSubscribe(1), id: undefined }],
    ["text that is not JSON", "{"],
    ["an extra key", { ...accountSubscribe(1), extra: 1 }],
    ["a ping with an id", { jsonrpc: "2.0", id: 1, method: "ping" }],
    [
      "an oversized message",
      { ...accountSubscribe(1), pad: "x".repeat(RELAY_MESSAGE_MAX_BYTES) },
    ],
    [
      "a log subscription to every transaction",
      { ...logsSubscribe(1), params: ["all"] },
    ],
    [
      "a log subscription naming another program",
      { ...logsSubscribe(1), params: [{ mentions: [MARKET] }] },
    ],
    [
      "a log subscription with an extra filter key",
      { ...logsSubscribe(1), params: [{ mentions: [PROGRAM], other: 1 }] },
    ],
    [
      "an account subscription parsed as JSON",
      { ...accountSubscribe(1), params: [MARKET, { encoding: "jsonParsed" }] },
    ],
    [
      "an account subscription to no address",
      { ...accountSubscribe(1), params: ["not an address"] },
    ],
    [
      "an unsubscribe naming no subscription",
      { ...unsubscribe(1, 7), params: [] },
    ],
  ])("closes the socket on %s", async (_, message) => {
    const { live, slots } = harness();
    const { browser, upstream } = await live();
    browser.deliver(message);
    expect(browser.closedWith?.code).toBe(CLOSE_REFUSED);
    expect(upstream.readyState).toBe(3);
    expect(upstream.sent).toEqual([]);
    expect(slots.open()).toBe(0);
  });

  it("closes the socket on a binary frame", async () => {
    const { live } = harness();
    const { browser } = await live();
    browser.deliver(accountSubscribe(1), true);
    expect(browser.closedWith?.code).toBe(CLOSE_REFUSED);
  });

  it("caps live subscriptions, counting a refused subscribe out", async () => {
    const { live } = harness();
    const { browser, upstream } = await live();
    for (let id = 1; id <= RELAY_MAX_SUBSCRIPTIONS; id++) {
      browser.deliver(id % 2 ? accountSubscribe(id) : logsSubscribe(id));
    }
    upstream.deliver({ jsonrpc: "2.0", id: 1, result: 7 });
    // A subscribe the provider refuses frees its place.
    upstream.deliver({ jsonrpc: "2.0", id: 2, error: { code: -32602 } });
    browser.deliver(accountSubscribe(5));
    expect(browser.closedWith).toBeNull();
    browser.deliver(accountSubscribe(6));
    expect(browser.closedWith?.reason).toBe("Subscription limit reached");
  });

  it("frees a place on unsubscribe, and takes it back when the provider refuses", async () => {
    const { live } = harness();
    const { browser, upstream } = await live();
    for (let id = 1; id <= RELAY_MAX_SUBSCRIPTIONS; id++) {
      browser.deliver(accountSubscribe(id));
      upstream.deliver({ jsonrpc: "2.0", id, result: 100 + id });
    }
    // Refused upstream: the place returns.
    browser.deliver(unsubscribe(10, 101));
    upstream.deliver({ jsonrpc: "2.0", id: 10, error: { code: -32602 } });
    // Accepted: the place stays free.
    browser.deliver(unsubscribe(11, 102));
    upstream.deliver({ jsonrpc: "2.0", id: 11, result: true });
    // One place free (102's), so one subscribe fits and the next does not.
    browser.deliver(accountSubscribe(12));
    expect(browser.closedWith).toBeNull();
    browser.deliver(accountSubscribe(13));
    expect(browser.closedWith?.reason).toBe("Subscription limit reached");
  });

  it("refuses an id still in flight, so replies cannot be crossed", async () => {
    // An unsubscribe and a subscribe sharing id 1: the unsubscribe's reply
    // would otherwise be read as the subscribe's, leaving the live
    // subscription uncounted.
    const { live } = harness();
    const { browser, upstream } = await live();
    browser.deliver({ ...unsubscribe(1, 999), method: "logsUnsubscribe" });
    browser.deliver(accountSubscribe(1));
    expect(browser.closedWith?.code).toBe(CLOSE_REFUSED);
    expect(upstream.sent).toHaveLength(1);
  });

  it("counts an unsubscribe reply as no subscription", async () => {
    const { live } = harness();
    const { browser, upstream } = await live();
    browser.deliver(unsubscribe(1, 999));
    upstream.deliver({ jsonrpc: "2.0", id: 1, result: false });
    for (let id = 2; id < 2 + RELAY_MAX_SUBSCRIPTIONS; id++) {
      browser.deliver(accountSubscribe(id));
    }
    expect(browser.closedWith).toBeNull();
  });

  it("closes a socket past its message budget", async () => {
    const { live } = harness();
    const { browser } = await live();
    for (let i = 0; i < RPC_RELAY_MESSAGE_LIMIT.capacity; i++) {
      browser.deliver({ jsonrpc: "2.0", method: "ping" });
    }
    expect(browser.closedWith).toBeNull();
    browser.deliver({ jsonrpc: "2.0", method: "ping" });
    expect(browser.closedWith?.reason).toBe("Message rate exceeded");
  });
});

describe("relayRpc lifetime", () => {
  it("pings the upstream every RPC_RELAY_PING_MS while open", async () => {
    const { live } = harness();
    const { browser, upstream } = await live();
    await vi.advanceTimersByTimeAsync(RPC_RELAY_PING_MS * 3);
    expect(upstream.pings).toBe(3);
    browser.close(1000);
    await vi.advanceTimersByTimeAsync(RPC_RELAY_PING_MS * 3);
    expect(upstream.pings).toBe(3);
  });

  it("closes the pair itself at RPC_RELAY_LIFETIME_MS, freeing the slot", async () => {
    const { live, slots } = harness();
    const { browser, upstream } = await live();
    await vi.advanceTimersByTimeAsync(RPC_RELAY_LIFETIME_MS - 1);
    expect(browser.closedWith).toBeNull();
    await vi.advanceTimersByTimeAsync(1);
    expect(browser.closedWith?.code).toBe(CLOSE_GOING_AWAY);
    expect(upstream.readyState).toBe(3);
    expect(slots.open()).toBe(0);
  });

  it("closes the upstream when the browser closes, and frees the slot", async () => {
    const { live, slots } = harness();
    const { browser, upstream } = await live();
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
    await vi.advanceTimersByTimeAsync(RPC_RELAY_UPSTREAM_OPEN_MS);
    expect(browser.closedWith?.reason).toBe("Upstream unavailable");
  });

  it("never puts the key in a log line or a close reason, naming the socket's host", async () => {
    const { open, live, lines } = harness();
    const reasons: string[] = [];
    const a = await open();
    a.upstream.emit("error", new Error(`failed ${ENV.RPC_PROVIDER_WS_URL}`));
    const b = await open();
    await vi.advanceTimersByTimeAsync(RPC_RELAY_UPSTREAM_OPEN_MS);
    const c = await live();
    c.browser.deliver({ jsonrpc: "2.0", id: 1, method: "getBalance" });
    for (const h of [a, b, c]) reasons.push(h.browser.closedWith?.reason ?? "");
    expect(lines.length).toBeGreaterThan(0);
    expect(lines.join("\n")).toContain("ws.provider.test");
    expect([...lines, ...reasons].join("\n")).not.toContain(KEY);
    for (const res of [a.res, b.res, c.res]) {
      expect(await res.text()).not.toContain(KEY);
    }
  });
});
