// cspell:word devtools
// The keyed RPC route's local check (`make frontend-keyed-check`): builds and
// starts the frontend with the proxy on, drives the swap page in a headless
// Chromium for a minute, and fails unless
//   1. the browser sent nothing to the provider's host;
//   2. the built client bundle holds neither that host nor `api-key`;
//   3. calls to /api/rpc settle near the app's steady rate after load, and
//      the route refused none of the app's own;
//   4. the provider accepts a call carrying RPC_PROVIDER_ORIGIN and refuses
//      one without it (its domain rule is set).
// It prints counts and hostnames, never a URL: the provider's URL is the key.
//
// The provider variables come from the environment, as `op run` resolves them
// (the Makefile runs this under it when .env.local holds `op://` lines). The
// browser is BROWSER, else the first Chromium found. No new dependency: the
// browser is driven over the DevTools protocol with Node's own WebSocket.

import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, readdir, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

const PORT = Number(process.env.KEYED_CHECK_PORT ?? 3100);
const DRIVE_MS = Number(process.env.KEYED_CHECK_MS ?? 60_000);
// Calls in the first part of the drive are the page load's burst; the rate is
// judged over what follows.
const LOAD_MS = 15_000;
if (!(DRIVE_MS > LOAD_MS)) {
  console.error(`keyed-check: KEYED_CHECK_MS must exceed ${LOAD_MS}`);
  process.exit(2);
}
// A loaded /swap tab's steady rate to the route, as measured (see
// RPC_PROXY_READ_LIMIT in lib/data/timings.ts), and the tolerance around it.
const STEADY_PER_SEC = 1.6;
// 1.25 puts the ceiling at the read bucket's 2/s refill: past it, one tab
// alone would be refused.
const STEADY_TOLERANCE = 1.25;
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
  const origin = process.env.RPC_PROVIDER_ORIGIN?.trim();
  if (!raw || raw.startsWith("op://") || !origin) {
    console.error(
      "keyed-check: RPC_PROVIDER_URL and RPC_PROVIDER_ORIGIN must be set and resolved; put their op:// references in frontend/.env.local and run make frontend-keyed-check",
    );
    process.exit(2);
  }
  return { url: new URL(raw), origin };
}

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
  const tally = { provider: 0, route: [], refused: 0, methods: {} };
  cdp.on(({ method, params }) => {
    if (method === "Network.requestWillBeSent") {
      const url = new URL(params.request.url);
      if (url.host === providerHost) tally.provider += 1;
      if (url.pathname !== ROUTE) return;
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
      if (requests.has(params.requestId) && params.response.status !== 200)
        tally.refused += 1;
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
    { url: `http://localhost:${PORT}/swap` },
    sessionId,
  );
  await sleep(DRIVE_MS);
  await cdp.close();
  await rm(userDataDir, { recursive: true, force: true }).catch(() => {});
  return { ...tally, start };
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
    console.log(
      `route calls: ${tally.route.length} total, ${steady.length} after load; by method: ${JSON.stringify(tally.methods)}`,
    );
    check(
      tally.provider === 0,
      `browser requests to the provider: ${tally.provider}`,
    );
    check(tally.route.length > 0, "the app called the route");
    check(
      rate <= STEADY_PER_SEC * STEADY_TOLERANCE,
      `route rate after load: ${rate.toFixed(3)}/s (about ${STEADY_PER_SEC}/s expected)`,
    );
    check(tally.refused === 0, `route calls refused: ${tally.refused}`);
  } finally {
    try {
      process.kill(-server.pid);
    } catch {
      // Already gone when it crashed at start; keep the error that says so.
    }
  }
  await domainRule(provider);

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
