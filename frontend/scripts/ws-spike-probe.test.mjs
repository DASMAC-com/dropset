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
// the site's, so the spike admits a foreign one.
const standIn = async ({ admitAll = false } = {}) => {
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
              handler(ws);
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
      "FAIL refusal: 503 from another origin",
    ]);
    expect(ok).toBe(false);
  });
});
