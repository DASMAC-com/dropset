// The websocket upgrade spike's probe (app/api/rpc/ws-spike/route.ts):
//
//   node scripts/ws-spike-probe.mjs https://<site>
//
// opens wss://<site>/api/rpc/ws-spike with the site's `Origin`, sends one
// message, and prints one line each for the upgrade (status), the echo (match
// or not) and the close (code and reason); then checks that a handshake from
// another origin is refused. It exits non-zero on any failure. An http:// site
// probes ws:// instead, for a local stand-in.

import { pathToFileURL } from "node:url";
import WebSocket from "ws";

export const SPIKE_PATH = "/api/rpc/ws-spike";
export const FOREIGN_ORIGIN = "https://ws-spike-probe.invalid";
const CLOSE_NORMAL = 1000;
const STEP_MS = 15_000;

// The spike's socket URL and the site's origin, from the site's URL.
export const target = (site) => {
  const url = new URL(site);
  if (url.protocol !== "https:" && url.protocol !== "http:") {
    throw new Error("the site must be an https:// or http:// URL");
  }
  const socket = new URL(SPIKE_PATH, url.origin);
  socket.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return { socketUrl: socket.href, origin: url.origin };
};

// Open a socket from `origin`: the handshake's status, and the open socket
// when it upgraded.
const handshake = (socketUrl, origin, stepMs) =>
  new Promise((resolve) => {
    const ws = new WebSocket(socketUrl, { origin, followRedirects: false });
    const done = (result) => {
      clearTimeout(timer);
      resolve(result);
    };
    const timer = setTimeout(() => {
      ws.terminate();
      done({ status: null, error: "timed out" });
    }, stepMs);
    // `upgrade` carries the status, and `open` follows it in the same tick.
    let status = null;
    ws.once("upgrade", (res) => {
      status = res.statusCode;
    });
    ws.once("open", () => done({ status, ws }));
    ws.once("unexpected-response", (_req, res) => {
      res.resume();
      ws.terminate();
      done({ status: res.statusCode });
    });
    // `on`, not `once`: a second error after the first must not go unheard.
    ws.on("error", (e) => done({ status: null, error: e.message }));
  });

// The first event of `event`'s kind on `ws`, or null at the step's timeout.
const next = (ws, event, stepMs) =>
  new Promise((resolve) => {
    const timer = setTimeout(() => resolve(null), stepMs);
    ws.once(event, (...args) => {
      clearTimeout(timer);
      resolve(args);
    });
  });

// Run the probe: `{ ok, lines }`, a line per check.
export async function probe(site, { stepMs = STEP_MS } = {}) {
  const { socketUrl, origin } = target(site);
  const lines = [];
  let ok = true;
  const report = (pass, line) => {
    ok &&= pass;
    lines.push(`${pass ? "ok  " : "FAIL"} ${line}`);
  };

  const own = await handshake(socketUrl, origin, stepMs);
  report(own.status === 101, `upgrade: ${own.status ?? own.error}`);
  if (own.ws) {
    const { ws } = own;
    const closed = next(ws, "close", stepMs);
    const message = next(ws, "message", stepMs);
    const sent = `ws-spike-probe ${Date.now()}`;
    ws.send(sent);
    const echo = await message;
    const matched = echo !== null && String(echo[0]) === sent;
    report(
      matched,
      `echo: ${echo === null ? "none" : matched ? "match" : "mismatch"}`,
    );
    const close = await closed;
    if (close === null) {
      ws.terminate();
      report(false, "close: none");
    } else {
      const [code, reason] = close;
      report(code === CLOSE_NORMAL, `close: ${code} ${String(reason)}`);
    }
  } else {
    report(false, "echo: skipped, no socket");
    report(false, "close: skipped, no socket");
  }

  const foreign = await handshake(socketUrl, FOREIGN_ORIGIN, stepMs);
  foreign.ws?.terminate();
  report(
    foreign.status === 403,
    `refusal: ${foreign.status ?? foreign.error} from another origin`,
  );
  return { ok, lines };
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  const site = process.argv[2];
  if (!site) {
    console.error("usage: node scripts/ws-spike-probe.mjs https://<site>");
    process.exit(2);
  }
  const { ok, lines } = await probe(site);
  for (const line of lines) console.log(line);
  process.exit(ok ? 0 : 1);
}
