// The probe against a stand-in server on a local port: the spike's own
// handler (lib/server/wsSpike.ts), with Vercel's upgrade stood in by `ws`'s
// `handleUpgrade`, which `upgradeWebSocket` wraps; and the same server with
// its origin check dropped, which the probe must fail.
import { createServer } from "node:http";
import { afterEach, describe, expect, it } from "vitest";
import { WebSocketServer } from "ws";
import { wsSpike } from "../lib/server/wsSpike";
import { probe, SPIKE_PATH, target } from "./ws-spike-probe.mjs";

let server;

// A stand-in on a free port; `admitAll` sends every handshake's `Origin` as
// the site's, so the spike admits a foreign one, and `serve` replaces the
// spike's echo on an upgraded socket.
const standIn = async ({ admitAll = false, serve } = {}) => {
  server = createServer();
  const handshakes = new WebSocketServer({ noServer: true });
  let site;
  server.on("upgrade", async (req, socket, head) => {
    const headers = new Headers();
    for (const [name, value] of Object.entries(req.headers)) {
      if (typeof value === "string") headers.set(name, value);
    }
    if (admitAll) headers.set("origin", site);
    const res = await wsSpike(
      new Request(`http://127.0.0.1${req.url}`, { headers }),
      {
        env: { RPC_PROVIDER_ORIGIN: site },
        upgrade: (handler) =>
          new Promise((resolve) =>
            handshakes.handleUpgrade(req, socket, head, (ws) => {
              (serve ?? handler)(ws);
              resolve(new Response(null, { status: 204 }));
            }),
          ),
      },
    );
    if (res.status !== 204) {
      socket.end(`HTTP/1.1 ${res.status} Refused\r\nConnection: close\r\n\r\n`);
    }
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  site = `http://127.0.0.1:${server.address().port}`;
  return site;
};

afterEach(async () => {
  if (!server) return;
  server.closeAllConnections();
  await new Promise((resolve) => server.close(resolve));
  server = undefined;
});

describe("the websocket spike's probe", () => {
  it("derives the socket URL and origin from the site", () => {
    expect(target("https://dropset.test/swap")).toEqual({
      socketUrl: `wss://dropset.test${SPIKE_PATH}`,
      origin: "https://dropset.test",
    });
    expect(() => target("ftp://dropset.test")).toThrow(/https/);
  });

  it("passes against the spike: upgrade, echo, normal close, refusal", async () => {
    const { ok, lines } = await probe(await standIn(), { stepMs: 2_000 });
    expect(lines).toEqual([
      "ok   upgrade: 101",
      "ok   echo: match",
      "ok   close: 1000 Echoed",
      "ok   refusal: 403 from another origin",
    ]);
    expect(ok).toBe(true);
  });

  it("fails when a handshake from another origin is upgraded", async () => {
    const { ok, lines } = await probe(await standIn({ admitAll: true }), {
      stepMs: 2_000,
    });
    expect(lines.at(-1)).toBe("FAIL refusal: 101 from another origin");
    expect(ok).toBe(false);
  });

  it("fails every check against a server that refuses the upgrade", async () => {
    server = createServer((_req, res) => res.end());
    server.on("upgrade", (_req, socket) =>
      socket.end("HTTP/1.1 503 Unavailable\r\nConnection: close\r\n\r\n"),
    );
    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
    const { ok, lines } = await probe(
      `http://127.0.0.1:${server.address().port}`,
      { stepMs: 2_000 },
    );
    expect(lines).toEqual([
      "FAIL upgrade: 503",
      "FAIL echo: skipped, no socket",
      "FAIL close: skipped, no socket",
      "FAIL refusal: 503 from another origin",
    ]);
    expect(ok).toBe(false);
  });

  it("fails a wrong echo and an abnormal close", async () => {
    const serve = (ws) =>
      ws.once("message", () => {
        ws.send("something else");
        ws.close(1011, "Broken");
      });
    const { ok, lines } = await probe(await standIn({ serve }), {
      stepMs: 2_000,
    });
    expect(lines.slice(0, 3)).toEqual([
      "ok   upgrade: 101",
      "FAIL echo: mismatch",
      "FAIL close: 1011 Broken",
    ]);
    expect(ok).toBe(false);
  });

  it("fails a socket that never echoes or closes, within its step", async () => {
    const { ok, lines } = await probe(await standIn({ serve: () => {} }), {
      stepMs: 300,
    });
    expect(lines.slice(0, 3)).toEqual([
      "ok   upgrade: 101",
      "FAIL echo: none",
      "FAIL close: none",
    ]);
    expect(ok).toBe(false);
  });
});
