// cspell:word devtools
// The keyed RPC route's local check (`make frontend-keyed-check`): builds and
// starts the frontend with the proxy on, drives a page (KEYED_CHECK_PAGE,
// the swap page by default) in a headless Chromium for a minute, and fails
// unless
//   1. the browser sent nothing to the provider's host;
//   2. the built client bundle holds neither that host nor `api-key`;
//   3. calls to /api/rpc settle near the app's steady rate after load, and
//      the route refused none of the app's own;
//   4. the page's document response set the `ds_session` cookie, and the
//      first call to the route carried it; and, for a returning visitor
//      whose cookie lapsed (a second load carrying the page's ETag and no
//      cookie, whose document may come back 304 without the cookie), the
//      route's answer set one;
//   5. the provider accepts a call carrying RPC_PROVIDER_ORIGIN and refuses
//      one without it (its domain rule is set), and accepts a websocket
//      handshake carrying it (one without is reported: a provider whose
//      websocket ignores the rule is noted, not failed);
//   6. with KEYED_CHECK_RELAY_URL set (a deploy's wss://<site>/api/rpc/ws),
//      the relay opens a socket from the site's origin, confirms a
//      subscription and delivers an account notification, and refuses a
//      handshake from another origin.
// The relay needs Vercel's runtime to upgrade (app/api/rpc/ws/route.ts), so
// the local build runs with RPC_RELAY unset and check 6 is skipped with a
// notice unless KEYED_CHECK_RELAY_URL names a deploy.
// It prints counts and hostnames, never a URL: the provider's URL is the key.
//
// The provider variables come from the environment, as `op run` resolves them
// (the Makefile runs this under it when .env.local holds `op://` lines). The
// browser is BROWSER, else the first Chromium found. The browser is driven
// over the DevTools protocol with Node's own WebSocket; the handshakes that
// set an `Origin` use `ws`, a dependency of the relay already.

import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, readdir, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import WebSocket from "ws";

const PORT = Number(process.env.KEYED_CHECK_PORT ?? 3100);
const DRIVE_MS = Number(process.env.KEYED_CHECK_MS ?? 60_000);
// Calls in the first part of the drive are the page load's burst; the rate is
// judged over what follows.
const LOAD_MS = 15_000;
if (!(DRIVE_MS > LOAD_MS)) {
  console.error(`keyed-check: KEYED_CHECK_MS must exceed ${LOAD_MS}`);
  process.exit(2);
}
// The page driven (KEYED_CHECK_PAGE, /swap by default) and a loaded tab's
// steady rate to the route on it, as measured (see RPC_PROXY_READ_LIMIT in
// lib/data/timings.ts), with the tolerance around it. Re-measured on
// 2026-12-06 by this script against a public stand-in upstream, at the
// default drive: /swap sent 4 calls in the 45 s after load on each of three
// runs (0.089/s), /vaults 117 on each of two (2.6/s), with no run-to-run
// spread. In that 45 s the ceilings allow about 10 and 150 calls: /swap's
// ceiling allows two and a half times the measured 4, and a return to the
// market feed's polling (one read every 3 s, 15 calls) would still fail it.
const STEADY_PER_SEC_BY_PAGE = { "/swap": 0.1, "/vaults": 2.6 };
const PAGE = process.env.KEYED_CHECK_PAGE ?? "/swap";
const STEADY_PER_SEC = Object.hasOwn(STEADY_PER_SEC_BY_PAGE, PAGE)
  ? STEADY_PER_SEC_BY_PAGE[PAGE]
  : undefined;
if (STEADY_PER_SEC === undefined) {
  console.error(
    `keyed-check: KEYED_CHECK_PAGE must be one of ${Object.keys(STEADY_PER_SEC_BY_PAGE).join(", ")}`,
  );
  process.exit(2);
}
// A rate past the measured one by more than this factor, plus a few calls'
// slack for a page as quiet as /swap, is a regression in the page's cadence,
// which the person bucket was sized from.
const STEADY_TOLERANCE = 1.25;
const STEADY_SLACK_PER_SEC = 0.1;
const ROUTE = "/api/rpc";

const BROWSERS = [
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/Applications/Chromium.app/Contents/MacOS/Chromium",
  "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
];

const failures = [];
const check = (ok, line) => {
  console.log(`${ok ? "ok  " : "FAIL"} ${line}`);
  if (!ok) failures.push(line);
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function providerUrl() {
  const raw = process.env.RPC_PROVIDER_URL?.trim();
  const ws = process.env.RPC_PROVIDER_WS_URL?.trim();
  const origin = process.env.RPC_PROVIDER_ORIGIN?.trim();
  if (
    !raw ||
    raw.startsWith("op://") ||
    !ws ||
    ws.startsWith("op://") ||
    !origin
  ) {
    console.error(
      "keyed-check: RPC_PROVIDER_URL, RPC_PROVIDER_WS_URL and RPC_PROVIDER_ORIGIN must be set and resolved; put their op:// references in frontend/.env.local and run make frontend-keyed-check",
    );
    process.exit(2);
  }
  return { url: new URL(raw), wsUrl: new URL(ws), origin };
}

// The clock sysvar changes every slot, so a subscription to it delivers a
// notification within a second or two.
const CLOCK = "SysvarC1ock11111111111111111111111111111111";

// Open a socket, with `origin` as its handshake's `Origin` (none when null),
// subscribe to the clock and wait for one notification. Settles on the
// first notification, a refused handshake, an error or `ms`. Its error's
// message is never printed: it can carry the URL.
const probeSocket = (url, origin, ms = 10_000) =>
  new Promise((resolve) => {
    const out = {
      opened: false,
      status: 0,
      subscribed: false,
      notified: false,
    };
    const ws = new WebSocket(url, {
      followRedirects: false,
      ...(origin ? { origin } : {}),
    });
    const done = () => {
      clearTimeout(timer);
      ws.terminate();
      resolve(out);
    };
    const timer = setTimeout(done, ms);
    ws.on("unexpected-response", (_req, res) => {
      out.status = res.statusCode ?? 0;
      done();
    });
    ws.on("error", done);
    ws.on("open", () => {
      out.opened = true;
      ws.send(
        JSON.stringify({
          jsonrpc: "2.0",
          id: 1,
          method: "accountSubscribe",
          params: [CLOCK, { encoding: "base64", commitment: "confirmed" }],
        }),
      );
    });
    ws.on("message", (data) => {
      let message;
      try {
        message = JSON.parse(String(data));
      } catch {
        return;
      }
      if (message.id === 1 && message.result !== undefined) {
        out.subscribed = true;
      }
      if (message.method === "accountNotification") {
        out.notified = true;
        done();
      }
    });
  });

// Run a command to completion with its output on this one's.
const run = (cmd, args) =>
  new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { stdio: "inherit" });
    child.on("exit", (code) =>
      code === 0 ? resolve() : reject(new Error(`${cmd} exited ${code}`)),
    );
  });

async function waitForHttp(url, ms) {
  const until = Date.now() + ms;
  while (Date.now() < until) {
    try {
      await fetch(url);
      return;
    } catch {
      await sleep(250);
    }
  }
  throw new Error(`nothing answered on port ${PORT}`);
}

async function* files(dir) {
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) yield* files(path);
    else yield path;
  }
}

// How many client bundle files hold each needle.
async function bundleHits(needles) {
  const hits = needles.map(() => 0);
  for await (const path of files(join(".next", "static"))) {
    const text = await readFile(path, "latin1");
    needles.forEach((needle, i) => {
      const found =
        typeof needle === "string" ? text.includes(needle) : needle.test(text);
      if (found) hits[i] += 1;
    });
  }
  return hits;
}

const withoutProvider = (env) =>
  Object.fromEntries(
    Object.entries(env).filter(([name]) => !name.startsWith("RPC_PROVIDER_")),
  );

// A minimal DevTools client: one browser socket, flattened page sessions.
async function devtools(userDataDir, browser) {
  const child = spawn(
    browser,
    [
      "--headless=new",
      "--remote-debugging-port=0",
      `--user-data-dir=${userDataDir}`,
      "--no-first-run",
      "--no-default-browser-check",
      "about:blank",
    ],
    // The browser needs none of the provider's variables; keep the key out
    // of its environment.
    { stdio: "ignore", env: withoutProvider(process.env) },
  );
  const portFile = join(userDataDir, "DevToolsActivePort");
  for (let i = 0; i < 100 && !existsSync(portFile); i++) await sleep(100);
  const [port, path] = (await readFile(portFile, "utf8")).split("\n");
  const ws = new WebSocket(`ws://127.0.0.1:${port}${path}`);
  await new Promise((resolve, reject) => {
    ws.onopen = resolve;
    ws.onerror = reject;
  });
  let nextId = 0;
  const pending = new Map();
  const listeners = [];
  ws.onmessage = ({ data }) => {
    const msg = JSON.parse(data);
    if (msg.id !== undefined) {
      pending.get(msg.id)?.(msg);
      pending.delete(msg.id);
    } else for (const listener of listeners) listener(msg);
  };
  const send = (method, params = {}, sessionId) =>
    new Promise((resolve, reject) => {
      const id = ++nextId;
      pending.set(id, (msg) =>
        msg.error ? reject(new Error(msg.error.message)) : resolve(msg.result),
      );
      ws.send(JSON.stringify({ id, method, params, sessionId }));
    });
  return {
    send,
    on: (listener) => listeners.push(listener),
    // Resolves once the browser has exited, so its profile can be removed.
    close: () => {
      ws.close();
      if (child.exitCode !== null || child.signalCode !== null) {
        return Promise.resolve();
      }
      const exited = new Promise((resolve) => child.once("exit", resolve));
      child.kill();
      return exited;
    },
  };
}

// Drive the swap page and tally what the browser sent.
async function drive(browser, providerHost) {
  const userDataDir = await mkdtemp(join(tmpdir(), "keyed-check-"));
  const cdp = await devtools(userDataDir, browser);
  const requests = new Map();
  const tally = {
    provider: 0,
    route: [],
    refused: 0,
    refusedBy: {},
    methods: {},
  };
  // The raw headers come in their own events, in either order with the
  // request's, so they are kept by request id and judged after the drive.
  // Only whether the cookie is present is kept, never its value.
  let documentId = null;
  let firstRouteId = null;
  const setsSession = new Map();
  const sendsSession = new Map();
  // The name is SESSION_COOKIE in lib/server/sessionCookie.ts, which this
  // plain-JS script cannot import.
  const hasSession = (text) => /(^|[;,\n]\s*)ds_session=/.test(text ?? "");
  // A redirect reuses the request id for every hop, so a hop's verdict is
  // kept rather than overwritten by the next.
  const mark = (map, id, seen) => map.set(id, map.get(id) === true || seen);
  const header = (headers, name) =>
    Object.entries(headers ?? {}).find(([k]) => k.toLowerCase() === name)?.[1];
  cdp.on(({ method, params }) => {
    if (method === "Network.responseReceivedExtraInfo") {
      mark(
        setsSession,
        params.requestId,
        hasSession(header(params.headers, "set-cookie")),
      );
    } else if (method === "Network.requestWillBeSentExtraInfo") {
      mark(
        sendsSession,
        params.requestId,
        hasSession(header(params.headers, "cookie")),
      );
    } else if (method === "Network.requestWillBeSent") {
      const url = new URL(params.request.url);
      if (params.type === "Document" && documentId === null) {
        documentId = params.requestId;
      }
      if (url.host === providerHost) tally.provider += 1;
      if (url.pathname !== ROUTE) return;
      firstRouteId ??= params.requestId;
      requests.set(params.requestId, true);
      tally.route.push(Date.now());
      try {
        const name = JSON.parse(params.request.postData ?? "{}").method;
        tally.methods[name] = (tally.methods[name] ?? 0) + 1;
      } catch {
        // A body that is not JSON counts in the route totals above, not in
        // the per-method census.
      }
    } else if (method === "Network.responseReceived") {
      const { status } = params.response;
      if (requests.has(params.requestId) && status !== 200) {
        tally.refused += 1;
        tally.refusedBy[status] = (tally.refusedBy[status] ?? 0) + 1;
      }
    }
  });
  const { targetId } = await cdp.send("Target.createTarget", {
    url: "about:blank",
  });
  const { sessionId } = await cdp.send("Target.attachToTarget", {
    targetId,
    flatten: true,
  });
  await cdp.send("Network.enable", {}, sessionId);
  await cdp.send("Page.enable", {}, sessionId);
  const start = Date.now();
  await cdp.send(
    "Page.navigate",
    { url: `http://localhost:${PORT}${PAGE}` },
    sessionId,
  );
  await sleep(DRIVE_MS);
  await cdp.close();
  await rm(userDataDir, { recursive: true, force: true }).catch(() => {});
  return {
    ...tally,
    start,
    documentSetCookie: setsSession.get(documentId) === true,
    firstRouteCookie: sendsSession.get(firstRouteId) === true,
  };
}

// A returning visitor whose cookie lapsed: the page revalidated with its ETag
// and no cookie, then one call to the route. A 304 carries no `set-cookie`
// (Vercel's edge drops the proxy's), so the route's answer must set it. The
// document's status is reported, not judged: `next start` need not answer 304.
async function lapsedVisitor() {
  const page = `http://localhost:${PORT}${PAGE}`;
  const first = await fetch(page);
  await first.body?.cancel();
  const etag = first.headers.get("etag");
  const doc = await fetch(page, {
    headers: etag === null ? {} : { "if-none-match": etag },
  });
  await doc.body?.cancel();
  const sets = (res) =>
    res.headers.getSetCookie().some((c) => c.startsWith("ds_session="));
  console.log(
    `lapsed visitor: document ${etag === null ? "without an ETag" : "revalidated"}, HTTP ${doc.status}, ${sets(doc) ? "set" : "did not set"} ds_session`,
  );
  const call = await fetch(`http://localhost:${PORT}${ROUTE}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "getSlot" }),
  });
  await call.body?.cancel();
  check(
    sets(call),
    `a route call without the cookie was handed one (HTTP ${call.status})`,
  );
}

// The provider's domain rule: one call with the site's origin, one without.
async function domainRule({ url, origin }) {
  const call = (headers) =>
    fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json", ...headers },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "getSlot" }),
      redirect: "error",
    }).then(
      async (res) => ({
        status: res.status,
        body: await res.json().catch(() => null),
      }),
      () => ({ status: 0, body: null }),
    );
  const withOrigin = await call({ origin });
  const without = await call({});
  check(
    withOrigin.status === 200 && withOrigin.body?.result !== undefined,
    `provider accepts a call from ${new URL(origin).host} (HTTP ${withOrigin.status})`,
  );
  // Any 4xx but a rate limit: the provider's own refusal status is its
  // choice.
  check(
    without.status >= 400 && without.status < 500 && without.status !== 429,
    `provider refuses a call with no origin (HTTP ${without.status})`,
  );
}

// The provider's websocket under the same rule. A socket without the origin
// that still opens is the provider's websocket ignoring the rule: noted, as
// the frontend's environment docs record, not failed.
async function socketDomainRule({ wsUrl, origin }) {
  const withOrigin = await probeSocket(wsUrl, origin);
  check(
    withOrigin.opened && withOrigin.subscribed,
    `provider's websocket accepts a handshake from ${new URL(origin).host}`,
  );
  const without = await probeSocket(wsUrl, null);
  // Status 0 is no answer at all (a timeout or a network error), which says
  // nothing about the rule either way.
  console.log(
    without.opened
      ? "note provider's websocket opened a handshake with no origin: it ignores the domain rule"
      : without.status === 0
        ? "note provider's websocket gave no answer to a handshake with no origin: inconclusive"
        : `ok   provider's websocket refuses a handshake with no origin (HTTP ${without.status})`,
  );
}

// A deploy's relay: a socket from the site's origin is relayed through to a
// notification, and one from another origin is refused before it opens.
async function relayChecks(relayUrl, origin) {
  const own = await probeSocket(relayUrl, origin);
  check(own.opened, "the relay opened a socket from the site's origin");
  check(own.subscribed, "the relay confirmed a subscription");
  check(own.notified, "the relay delivered an account notification");
  const foreign = await probeSocket(relayUrl, "https://keyed-check.invalid");
  check(
    !foreign.opened && foreign.status === 403,
    `the relay refuses a handshake from another origin (HTTP ${foreign.status})`,
  );
}

async function main() {
  const provider = providerUrl();
  const host = provider.url.host;
  const browser =
    process.env.BROWSER || BROWSERS.find((path) => existsSync(path));
  if (!browser) {
    console.error("keyed-check: no Chromium found; set BROWSER to one");
    process.exit(2);
  }
  console.log(`keyed-check: provider ${provider.url.hostname}`);
  // `next start` cannot upgrade a socket, so the local build keeps the relay
  // off: on, the app's market feed would fall back to polling and the route
  // rate below would measure the fallback. Set empty rather than deleted:
  // Next loads .env.local for a key not already in the environment, so a
  // deleted one set there would come back; empty reads as off.
  if (process.env.RPC_RELAY?.trim()) {
    console.log("keyed-check: RPC_RELAY off for the local build");
  }
  process.env.RPC_RELAY = "";

  await run("pnpm", ["build"]);
  // `api-key` as the key's parameter, not the `x-api-key` header name the
  // DFlow client sends through its own route.
  const [hostHits, keyHits] = await bundleHits([host, /(?<!x-)api-key/]);
  check(
    hostHits === 0,
    `bundle files holding the provider's host: ${hostHits}`,
  );
  check(keyHits === 0, `bundle files holding "api-key": ${keyHits}`);

  // A server already on the port would answer the probe below in place of
  // the build just made, and the new one would die on the taken port.
  if (
    await fetch(`http://localhost:${PORT}/`).then(
      () => true,
      () => false,
    )
  ) {
    console.error(
      `keyed-check: something already answers on port ${PORT}; stop it, or set KEYED_CHECK_PORT`,
    );
    process.exit(2);
  }
  // Its own process group, so the stop reaches the next server pnpm starts.
  const server = spawn("pnpm", ["start", "-p", String(PORT)], {
    stdio: ["ignore", "ignore", "inherit"],
    detached: true,
  });
  try {
    await waitForHttp(`http://localhost:${PORT}/`, 60_000);
    const tally = await drive(browser, host);
    const steady = tally.route.filter((at) => at - tally.start >= LOAD_MS);
    const rate = steady.length / ((DRIVE_MS - LOAD_MS) / 1000);
    // The most calls in any 2 s window: the burst the read bucket's capacity
    // must carry.
    const burst = Math.max(
      0,
      ...tally.route.map(
        (at) => tally.route.filter((t) => t >= at && t < at + 2_000).length,
      ),
    );
    console.log(
      `route calls: ${tally.route.length} total, ${steady.length} after load, at most ${burst} in 2 s; by method: ${JSON.stringify(tally.methods)}`,
    );
    check(
      tally.provider === 0,
      `browser requests to the provider: ${tally.provider}`,
    );
    check(tally.route.length > 0, "the app called the route");
    check(
      rate <= STEADY_PER_SEC * STEADY_TOLERANCE + STEADY_SLACK_PER_SEC,
      `route rate after load: ${rate.toFixed(3)}/s (about ${STEADY_PER_SEC}/s expected)`,
    );
    check(
      tally.refused === 0,
      `route calls refused: ${tally.refused}, by status: ${JSON.stringify(tally.refusedBy)}`,
    );
    check(
      tally.documentSetCookie,
      "the document response set the ds_session cookie",
    );
    check(
      tally.firstRouteCookie,
      "the first route call carried the ds_session cookie",
    );
    await lapsedVisitor();
  } finally {
    try {
      process.kill(-server.pid);
    } catch {
      // Already gone when it crashed at start; keep the error that says so.
    }
  }
  await domainRule(provider);
  await socketDomainRule(provider);
  const relayUrl = process.env.KEYED_CHECK_RELAY_URL?.trim();
  if (relayUrl) {
    await relayChecks(relayUrl, provider.origin);
  } else {
    console.log(
      "skip the relay: `next start` cannot upgrade a socket (the upgrade is Vercel's); set KEYED_CHECK_RELAY_URL=wss://<site>/api/rpc/ws to check a deploy's relay",
    );
  }

  console.log(
    failures.length === 0
      ? "keyed-check: passed"
      : `keyed-check: ${failures.length} check(s) failed`,
  );
  process.exit(failures.length === 0 ? 0 : 1);
}

main().catch((error) => {
  // The message only: a fetch error's cause can carry the URL.
  console.error(
    `keyed-check: ${error instanceof Error ? error.message : error}`,
  );
  process.exit(1);
});
