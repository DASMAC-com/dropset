// cspell:word publicnode

// Count the JSON-RPC requests one visible swap tab sends to the public
// endpoint, and fail above the market feed's budget. No secret and no
// dependency: it serves the frontend against the standing free endpoint, drives
// a Chromium-family browser headless over the DevTools protocol, and counts
// every JSON-RPC call the page makes over HTTP (a batch counts each entry) and
// over the websocket, the socket client's keepalive pings aside.
//
//   node scripts/rpc-rate-check.mjs [--mode push|poll] [--seconds 60]
//     [--warmup 20] [--url http://localhost:3000/swap] [--browser <path>]
//
// Without --url it starts `next dev` on a spare port pointed at PublicNode,
// with the keyed primary cleared. The warmup is excluded: page load, the
// genesis checks, the pair lookup and the feed's first snapshot are one-offs,
// not the steady rate the budget is about.
//
// The budgets are the market feed's figures plus the chain clock's throttled
// getBlockTime (one per 30 s, lib/data/timings.ts): with push, one safety-net
// getAccountInfo per 15 s, about 0.07 a second; in poll fallback, one per 3 s,
// about 0.33.

import { spawn } from "node:child_process";
import {
  existsSync,
  mkdtempSync,
  openSync,
  readFileSync,
  rmSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

const PUBLIC_RPC = "https://solana-rpc.publicnode.com";
const PUBLIC_WS = "wss://solana-rpc.publicnode.com";
const CLOCK_RATE = 1 / 30;
const BUDGETS = { push: 0.07 + CLOCK_RATE, poll: 0.33 + CLOCK_RATE };
const BROWSERS = [
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/Applications/Chromium.app/Contents/MacOS/Chromium",
  "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
];

function parseArgs(argv) {
  const args = { mode: "push", seconds: 60, warmup: 20 };
  for (let i = 0; i < argv.length; i += 2) {
    const key = argv[i]?.replace(/^--/, "");
    const value = argv[i + 1];
    if (!key || value === undefined) throw new Error(`bad argument ${argv[i]}`);
    args[key] = ["seconds", "warmup"].includes(key) ? Number(value) : value;
  }
  if (!(args.mode in BUDGETS)) throw new Error("--mode is push or poll");
  return args;
}

const findBrowser = (explicit) => {
  const path = explicit ?? process.env.CHROME_PATH ?? BROWSERS.find(existsSync);
  if (!path) {
    throw new Error("no Chromium-family browser found; pass --browser <path>");
  }
  return path;
};

async function waitForPage(url, timeoutMs, check = () => {}) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    check();
    try {
      const res = await fetch(url);
      if (res.ok) return;
    } catch {
      // Not listening yet.
    }
    await sleep(1_000);
  }
  throw new Error(`${url} did not answer within ${timeoutMs / 1000}s`);
}

function startDevServer(port) {
  const env = {
    ...process.env,
    NEXT_PUBLIC_CLUSTER: "mainnet",
    NEXT_PUBLIC_RPC_URL: PUBLIC_RPC,
    NEXT_PUBLIC_WS_URL: PUBLIC_WS,
    // Defined-but-empty wins over .env.local, which may carry a keyed one.
    NEXT_PUBLIC_PRIMARY_RPC_URL: "",
    NEXT_PUBLIC_PRIMARY_WS_URL: "",
  };
  // A private directory, and an exclusive create inside it, so the log can
  // never be a path someone else planted in a shared temp root. It is kept
  // after the run: a dead server's error names it.
  const log = join(mkdtempSync(join(tmpdir(), "rpc-rate-check-next-")), "log");
  const out = openSync(log, "wx");
  const proc = spawn("pnpm", ["exec", "next", "dev", "-p", String(port)], {
    env,
    stdio: ["ignore", out, out],
    detached: true,
  });
  let exited = null;
  proc.on("exit", (code) => {
    exited = code;
  });
  return {
    pid: proc.pid,
    log,
    // Throws once the server has died, naming its log.
    check: () => {
      if (exited !== null) {
        const tail = readFileSync(log, "utf8").trim().split("\n").slice(-15);
        throw new Error(
          `next dev exited (code ${exited}); log ${log}:\n${tail.join("\n")}`,
        );
      }
    },
  };
}

async function launchBrowser(path) {
  const profile = mkdtempSync(join(tmpdir(), "rpc-rate-check-"));
  const proc = spawn(
    path,
    [
      "--headless=new",
      "--remote-debugging-port=0",
      `--user-data-dir=${profile}`,
      "--no-first-run",
      "--no-default-browser-check",
      "about:blank",
    ],
    { stdio: "ignore" },
  );
  const portFile = join(profile, "DevToolsActivePort");
  for (let i = 0; i < 100 && !existsSync(portFile); i++) await sleep(100);
  if (!existsSync(portFile)) {
    // Not handed back to the caller, so it is stopped and removed here.
    proc.kill();
    rmSync(profile, { recursive: true, force: true });
    throw new Error(`${path} did not open a DevTools port within 10s`);
  }
  const [port] = readFileSync(portFile, "utf8").split("\n");
  return { proc, profile, port };
}

// A minimal DevTools-protocol client over the global WebSocket.
async function connect(wsUrl) {
  const ws = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => {
    ws.onopen = resolve;
    ws.onerror = reject;
  });
  let nextId = 1;
  const pending = new Map();
  const handlers = new Map();
  ws.onmessage = (e) => {
    const msg = JSON.parse(String(e.data));
    if (msg.id && pending.has(msg.id)) {
      pending.get(msg.id)(msg);
      pending.delete(msg.id);
    } else if (msg.method) {
      handlers.get(msg.method)?.(msg.params);
    }
  };
  return {
    send: (method, params = {}) =>
      new Promise((resolve) => {
        const id = nextId++;
        pending.set(id, resolve);
        ws.send(JSON.stringify({ id, method, params }));
      }),
    on: (method, handler) => handlers.set(method, handler),
    close: () => ws.close(),
  };
}

// The JSON-RPC method names in one payload, or none when it is not JSON-RPC.
function rpcMethods(payload) {
  try {
    const parsed = JSON.parse(payload);
    const calls = Array.isArray(parsed) ? parsed : [parsed];
    return calls
      .filter((c) => c && c.jsonrpc === "2.0" && typeof c.method === "string")
      .map((c) => c.method);
  } catch {
    return [];
  }
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const port = 3900 + Math.floor(Math.random() * 90);
  const url = args.url ?? `http://localhost:${port}/swap`;
  const server = args.url ? null : startDevServer(port);
  let browser = null;
  const cleanup = () => {
    if (browser) {
      browser.proc.kill();
      rmSync(browser.profile, { recursive: true, force: true });
      browser = null;
    }
    // The dev server runs in its own process group, out of reach of the
    // terminal's Ctrl-C, so the whole group is taken here; it is already
    // gone if the server died.
    try {
      if (server?.pid) process.kill(-server.pid);
    } catch {
      // ESRCH: nothing left to stop.
    }
  };
  for (const signal of ["SIGINT", "SIGTERM"]) {
    process.once(signal, () => {
      cleanup();
      process.exit(130);
    });
  }
  try {
    console.log(`waiting for ${url}`);
    await waitForPage(url, 180_000, server?.check);
    browser = await launchBrowser(findBrowser(args.browser));
    const res = await fetch(
      `http://127.0.0.1:${browser.port}/json/new?about:blank`,
      { method: "PUT" },
    );
    const page = await connect((await res.json()).webSocketDebuggerUrl);

    let counting = false;
    const counts = new Map();
    const record = (methods) => {
      if (!counting) return;
      for (const m of methods) counts.set(m, (counts.get(m) ?? 0) + 1);
    };
    page.on("Network.requestWillBeSent", ({ request }) => {
      if (request.method === "POST" && request.postData) {
        record(rpcMethods(request.postData));
      }
    });
    page.on("Network.webSocketFrameSent", ({ response }) =>
      record(rpcMethods(response.payloadData)),
    );
    await page.send("Network.enable");
    await page.send("Page.navigate", { url });

    console.log(`warming up for ${args.warmup}s`);
    await sleep(args.warmup * 1000);
    counting = true;
    console.log(`counting for ${args.seconds}s`);
    await sleep(args.seconds * 1000);
    counting = false;
    page.close();

    // The websocket client's keepalive `ping` frames are reported but not
    // budgeted: they hold the socket open and call no method on the node.
    const pings = counts.get("ping") ?? 0;
    counts.delete("ping");
    const total = [...counts.values()].reduce((a, b) => a + b, 0);
    console.log(`  (keepalive pings, not counted: ${pings})`);
    const rate = total / args.seconds;
    const budget = BUDGETS[args.mode];
    for (const [method, n] of [...counts].sort((a, b) => b[1] - a[1])) {
      console.log(`  ${method.padEnd(24)} ${n}`);
    }
    const sawFeed =
      counts.has("getAccountInfo") || counts.has("accountSubscribe");
    if (!sawFeed) {
      console.log(
        "note: no market-account read in the window; the pair shown may " +
          "have no market on this cluster, so the feed never opened",
      );
    }
    const verdict = rate <= budget ? "PASS" : "FAIL";
    console.log(
      `${verdict} ${total} request(s) in ${args.seconds}s = ` +
        `${rate.toFixed(3)}/s (budget ${budget.toFixed(3)}/s, ${args.mode})`,
    );
    process.exitCode = rate <= budget ? 0 : 1;
  } finally {
    cleanup();
  }
}

main().catch((e) => {
  console.error(e instanceof Error ? e.message : e);
  process.exit(2);
});
