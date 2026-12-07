// The relay over real sockets: a browser socket through `relayRpc` and
// `bridge` to a stand-in provider, each on a local port. Vercel's upgrade is
// stood in by `ws`'s own `handleUpgrade`, which `upgradeWebSocket` wraps.
import { createServer, type IncomingMessage, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import type { Duplex } from "node:stream";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import WebSocket, { WebSocketServer } from "ws";
import { socketSlots } from "./clientLimit";
import { CLOSE_UPSTREAM, type RelaySocket, relayRpc } from "./rpcRelay";

const KEY = "sentinel-key-6f1d2c";
const SITE = "https://dropset.test";

const port = (server: Server | WebSocketServer) =>
  (server.address() as AddressInfo).port;

const listening = <T extends Server | WebSocketServer>(server: T) =>
  new Promise<T>((resolve) => server.once("listening", () => resolve(server)));

type Stage = {
  provider: WebSocketServer;
  relay: Server;
  origins: (string | undefined)[];
  slots: ReturnType<typeof socketSlots>;
};

let stage: Stage;

beforeEach(async () => {
  const origins: (string | undefined)[] = [];
  const provider = await listening(new WebSocketServer({ port: 0 }));
  provider.on("connection", (socket, req) => {
    origins.push(req.headers.origin);
    socket.on("message", (data) => {
      const call = JSON.parse(String(data));
      if (call.method !== "accountSubscribe") return;
      socket.send(JSON.stringify({ jsonrpc: "2.0", id: call.id, result: 1 }));
      socket.send(
        JSON.stringify({
          jsonrpc: "2.0",
          method: "accountNotification",
          params: { subscription: 1, result: { context: { slot: 7 } } },
        }),
      );
    });
  });

  const env = {
    RPC_RELAY: "1",
    RPC_PROVIDER_URL: `http://127.0.0.1:${port(provider)}/?api-key=${KEY}`,
    RPC_PROVIDER_WS_URL: `ws://127.0.0.1:${port(provider)}/?api-key=${KEY}`,
    RPC_PROVIDER_ORIGIN: SITE,
  };
  const slots = socketSlots({ person: 4, room: 40, instance: 100 });
  const handshakes = new WebSocketServer({ noServer: true });
  const relay = createServer();
  relay.on("upgrade", async (req: IncomingMessage, socket: Duplex, head) => {
    const headers = new Headers();
    for (const [name, value] of Object.entries(req.headers)) {
      if (typeof value === "string") headers.set(name, value);
    }
    const res = await relayRpc(
      new Request(`http://127.0.0.1${req.url}`, { headers }),
      {
        env,
        slots,
        log: () => {},
        upgrade: (handler) =>
          new Promise((resolve) =>
            handshakes.handleUpgrade(req, socket, head, (ws) => {
              handler(ws as unknown as RelaySocket);
              resolve(new Response(null, { status: 204 }));
            }),
          ),
      },
    );
    if (res.status !== 204) {
      socket.end(`HTTP/1.1 ${res.status} Refused\r\nConnection: close\r\n\r\n`);
    }
  });
  relay.listen(0);
  await listening(relay);
  stage = { provider, relay, origins, slots };
});

afterEach(async () => {
  for (const client of stage.provider.clients) client.terminate();
  await new Promise((r) => stage.provider.close(r));
  stage.relay.closeAllConnections();
  await new Promise((r) => stage.relay.close(r));
});

const browser = (origin: string) =>
  new WebSocket(`ws://127.0.0.1:${port(stage.relay)}/api/rpc/ws`, { origin });

const next = (ws: WebSocket, event: "open" | "message" | "close") =>
  new Promise<unknown[]>((resolve) =>
    ws.once(event, (...args: unknown[]) => resolve(args)),
  );

describe("the relay over real sockets", () => {
  it("relays a subscription, then meets a forced upstream close with a close", async () => {
    const ws = browser(SITE);
    await next(ws, "open");
    const messages: unknown[] = [];
    ws.on("message", (data) => messages.push(JSON.parse(String(data))));
    ws.send(
      JSON.stringify({
        jsonrpc: "2.0",
        id: 1,
        method: "accountSubscribe",
        params: ["Market1111111111111111111111111111111111111", {}],
      }),
    );
    while (messages.length < 2) await next(ws, "message");
    expect(messages).toEqual([
      { jsonrpc: "2.0", id: 1, result: 1 },
      expect.objectContaining({ method: "accountNotification" }),
    ]);
    expect(stage.origins).toEqual([SITE]);
    expect(stage.slots.open()).toBe(1);

    // The function's maximum duration, as the provider side sees it.
    const closed = next(ws, "close");
    for (const client of stage.provider.clients) client.terminate();
    const [code, reason] = await closed;
    expect(code).toBe(CLOSE_UPSTREAM);
    expect(String(reason)).not.toContain(KEY);
    expect(stage.slots.open()).toBe(0);

    // A fresh socket after it is relayed as the first was.
    const again = browser(SITE);
    await next(again, "open");
    expect(stage.slots.open()).toBe(1);
    again.close();
  });

  it("refuses a handshake from another origin before the provider sees it", async () => {
    const ws = browser("https://evil.test");
    const [, res] = await new Promise<unknown[]>((resolve) =>
      ws.once("unexpected-response", (...args: unknown[]) => resolve(args)),
    );
    expect((res as IncomingMessage).statusCode).toBe(403);
    // Terminating a socket refused mid-handshake reports it as an error.
    ws.on("error", () => {});
    ws.terminate();
    expect(stage.origins).toEqual([]);
  });
});
