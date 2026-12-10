import { afterEach, describe, expect, it, vi } from "vitest";
import { RPC_PROXY_READ_LIMIT, RPC_PROXY_SEND_LIMIT } from "../data/timings";
import { proxyFlags, rpcProvider } from "./apiProxy";
import { clientLimiter } from "./clientLimit";
import { forwardRpc, RPC_BODY_MAX_BYTES, type RpcLimiters } from "./rpcProxy";
import {
  isSessionId,
  newSessionId,
  SESSION_COOKIE,
  SESSION_MAX_AGE_SECS,
} from "./sessionCookie";

// A sentinel key: no log line, error or response may ever carry it.
const KEY = "sentinel-key-6f1d2c";
const ENV = {
  RPC_PROVIDER_URL: `https://rpc.provider.test/?api-key=${KEY}`,
  RPC_PROVIDER_WS_URL: `wss://rpc.provider.test/?api-key=${KEY}`,
  RPC_PROVIDER_ORIGIN: "https://dropset.test",
};

type Seen = { url: string; init: RequestInit };

const stubUpstream = (reply: () => Response | Promise<Response>): Seen[] => {
  const seen: Seen[] = [];
  vi.stubGlobal("fetch", async (input: URL, init: RequestInit) => {
    seen.push({ url: input.toString(), init });
    return reply();
  });
  return seen;
};

const json = (body: unknown, status = 200, headers = {}) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });

const rpcCall = (method: string, id = 1) =>
  JSON.stringify({ jsonrpc: "2.0", id, method, params: [] });

const post = (body: string, headers: Record<string, string> = {}) =>
  new Request("https://app.test/api/rpc", {
    method: "POST",
    headers: { "content-type": "application/json", ...headers },
    body,
  });

const fresh = (): RpcLimiters => ({
  reads: clientLimiter(RPC_PROXY_READ_LIMIT),
  sends: clientLimiter(RPC_PROXY_SEND_LIMIT),
});

const send = (req: Request, env: Record<string, string> = ENV) =>
  forwardRpc(req, { env, limiters: fresh() });

// Every console channel, captured, so the sentinel check covers them all.
const captureConsole = () => {
  const lines: string[] = [];
  for (const level of ["log", "info", "warn", "error", "debug"] as const) {
    vi.spyOn(console, level).mockImplementation((...args: unknown[]) => {
      lines.push(args.map(String).join(" "));
    });
  }
  return lines;
};

const visible = async (res: Response) =>
  `${[...res.headers.entries()].join(";")}|${await res.text()}`;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("forwardRpc refusals", () => {
  it("refuses any method but POST", async () => {
    const seen = stubUpstream(() => json({}));
    const res = await send(new Request("https://app.test/api/rpc"));
    expect(res.status).toBe(405);
    expect(res.headers.get("allow")).toBe("POST");
    expect(seen).toEqual([]);
  });

  it("refuses a cross-site browser request", async () => {
    const seen = stubUpstream(() => json({}));
    const res = await send(
      post(rpcCall("getSlot"), { "sec-fetch-site": "cross-site" }),
    );
    expect(res.status).toBe(403);
    expect(seen).toEqual([]);
  });

  it("refuses a body that is not declared JSON", async () => {
    const seen = stubUpstream(() => json({}));
    for (const type of ["text/plain", ""]) {
      const res = await send(
        post(rpcCall("getSlot"), { "content-type": type }),
      );
      expect(res.status).toBe(415);
    }
    expect(seen).toEqual([]);
  });

  it("admits a same-origin browser request and a non-browser one", async () => {
    stubUpstream(() => json({ jsonrpc: "2.0", id: 1, result: 7 }));
    const cases: Record<string, string>[] = [
      { "sec-fetch-site": "same-origin" },
      {},
    ];
    for (const headers of cases) {
      expect((await send(post(rpcCall("getSlot"), headers))).status).toBe(200);
    }
  });

  it("refuses a body over the cap, declared or not", async () => {
    const seen = stubUpstream(() => json({}));
    const big = "x".repeat(RPC_BODY_MAX_BYTES + 1);
    expect((await send(post(big))).status).toBe(413);
    // A streamed body carries no length; it is cut off at the cap.
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(big));
        controller.close();
      },
    });
    const streamed = new Request("https://app.test/api/rpc", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: stream,
      duplex: "half",
    } as RequestInit);
    expect((await send(streamed)).status).toBe(413);
    expect(seen).toEqual([]);
  });

  it("refuses a batch, a non-object and a body naming no method", async () => {
    const seen = stubUpstream(() => json({}));
    for (const body of [
      `[${rpcCall("getSlot")}]`,
      "not json",
      "42",
      JSON.stringify({ jsonrpc: "2.0", id: 1 }),
    ]) {
      expect((await send(post(body))).status).toBe(400);
    }
    expect(seen).toEqual([]);
  });

  it("answers an unlisted method with -32601 and never reads the key", async () => {
    const seen = stubUpstream(() => json({}));
    // An unresolved reference would be a 500 if the key were read.
    const res = await send(post(rpcCall("getProgramAccounts", 9)), {
      ...ENV,
      RPC_PROVIDER_URL: "op://vault/item/url",
    });
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({
      jsonrpc: "2.0",
      id: 9,
      error: { code: -32601, message: "Method not found" },
    });
    expect(seen).toEqual([]);
  });

  it("limits reads and sends on their own buckets, with retry-after", async () => {
    stubUpstream(() => json({ jsonrpc: "2.0", id: 1, result: "sig" }));
    const limiters: RpcLimiters = {
      reads: clientLimiter({
        person: { capacity: 2, refillPerSec: 0.5 },
        room: { capacity: 20, refillPerSec: 5 },
      }),
      sends: clientLimiter({
        person: { capacity: 1, refillPerSec: 0.2 },
        room: { capacity: 10, refillPerSec: 2 },
      }),
    };
    const from = (method: string) =>
      forwardRpc(post(rpcCall(method), { "x-real-ip": "203.0.113.5" }), {
        env: ENV,
        limiters,
      });
    expect((await from("sendTransaction")).status).toBe(200);
    const refused = await from("sendTransaction");
    expect(refused.status).toBe(429);
    expect(refused.headers.get("retry-after")).toBe("5");
    // The send bucket being empty leaves the reads untouched.
    expect((await from("getSlot")).status).toBe(200);
    expect((await from("getSlot")).status).toBe(200);
    expect((await from("getSlot")).status).toBe(429);
  });

  it("is a 500 with the provider unset, naming no URL", async () => {
    stubUpstream(() => json({}));
    const res = await send(post(rpcCall("getSlot")), {});
    expect(res.status).toBe(500);
  });
});

describe("forwardRpc forwarding", () => {
  it("sends the call with the site's origin and the caller's signal, refusing redirects", async () => {
    const seen = stubUpstream(() => json({ jsonrpc: "2.0", id: 1, result: 7 }));
    const body = rpcCall("getBalance");
    const req = post(body);
    const res = await send(req);
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ jsonrpc: "2.0", id: 1, result: 7 });
    expect(seen).toHaveLength(1);
    const [sent] = seen as [Seen];
    expect(sent.url).toBe(ENV.RPC_PROVIDER_URL);
    expect(sent.init.method).toBe("POST");
    expect(JSON.parse(sent.init.body as string)).toEqual(JSON.parse(body));
    expect(sent.init.redirect).toBe("error");
    expect(sent.init.signal).toBe(req.signal);
    expect((sent.init.headers as Record<string, string>).origin).toBe(
      "https://dropset.test",
    );
  });

  it("forwards the call it judged, never a second method key", async () => {
    const seen = stubUpstream(() => json({ jsonrpc: "2.0", id: 1, result: 7 }));
    // JSON.parse keeps the last duplicate: the route judges getSlot, and the
    // provider must receive only getSlot, whatever its own parser keeps.
    const body =
      '{"jsonrpc":"2.0","id":1,"method":"getProgramAccounts","params":[],"method":"getSlot"}';
    expect((await send(post(body))).status).toBe(200);
    const [sent] = seen as [Seen];
    expect(sent.init.body).not.toContain("getProgramAccounts");
    expect(JSON.parse(sent.init.body as string).method).toBe("getSlot");
  });

  it.each([
    429, 403, 503,
  ])("passes the provider's %i through, retry-after included", async (status) => {
    stubUpstream(() =>
      json({ jsonrpc: "2.0", error: { code: -32005 } }, status, {
        "retry-after": "3",
        "set-cookie": "upstream=1",
      }),
    );
    // A caller with a session, so the route sets no cookie of its own.
    const res = await send(
      post(rpcCall("getSlot"), {
        cookie: `${SESSION_COOKIE}=${newSessionId()}`,
      }),
    );
    expect(res.status).toBe(status);
    expect(res.headers.get("retry-after")).toBe("3");
    expect(res.headers.get("set-cookie")).toBeNull();
  });

  it("replaces a non-JSON body, a 2xx becoming a 502", async () => {
    stubUpstream(() => new Response("<html>edge</html>", { status: 200 }));
    expect((await send(post(rpcCall("getSlot")))).status).toBe(502);
    stubUpstream(() => new Response("<html>busy</html>", { status: 503 }));
    const res = await send(post(rpcCall("getSlot")));
    expect(res.status).toBe(503);
    expect(res.headers.get("content-type")).toBe("application/json");
  });

  it("is a 502 on a network failure", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new TypeError(`fetch failed: ${ENV.RPC_PROVIDER_URL}`);
    });
    expect((await send(post(rpcCall("getSlot")))).status).toBe(502);
  });
});

describe("forwardRpc's session fallback", () => {
  // The cookie the response sets for `ds_session`, or null.
  const sessionSet = (res: Response): string | null => {
    const set = res.headers
      .getSetCookie()
      .find((c) => c.startsWith("ds_session="));
    return set ?? null;
  };

  it("hands a caller without a session a fresh one, whatever the answer", async () => {
    stubUpstream(() => json({ jsonrpc: "2.0", id: 1, result: 7 }));
    const answers = [
      await send(post(rpcCall("getSlot"))),
      await send(new Request("https://app.test/api/rpc")),
      await send(post(rpcCall("getProgramAccounts"))),
    ];
    expect(answers.map((res) => res.status)).toEqual([200, 405, 200]);
    for (const res of answers) {
      const set = sessionSet(res) ?? "";
      const value = set.slice("ds_session=".length).split(";")[0] ?? "";
      expect(isSessionId(value), set).toBe(true);
      expect(set).toMatch(/HttpOnly/i);
      expect(set).toMatch(/Secure/i);
      expect(set).toMatch(/SameSite=Strict/i);
      expect(set).toMatch(/Path=\//);
      expect(set).toContain(`Max-Age=${SESSION_MAX_AGE_SECS}`);
    }
    expect(await answers[0]?.json()).toEqual({
      jsonrpc: "2.0",
      id: 1,
      result: 7,
    });
  });

  it("sets one on a refusal by the caller's bucket too", async () => {
    stubUpstream(() => json({ jsonrpc: "2.0", id: 1, result: 7 }));
    const limit = { capacity: 1, refillPerSec: 0.2 };
    const limiters: RpcLimiters = {
      reads: clientLimiter({ person: limit, room: limit }),
      sends: clientLimiter({ person: limit, room: limit }),
    };
    const call = () =>
      forwardRpc(post(rpcCall("getSlot")), { env: ENV, limiters });
    expect((await call()).status).toBe(200);
    const refused = await call();
    expect(refused.status).toBe(429);
    expect(sessionSet(refused)).not.toBeNull();
  });

  it("keeps the provider's refusal whole and drops its cookie, marking it no-store", async () => {
    stubUpstream(() =>
      json({ jsonrpc: "2.0", error: { code: -32005 } }, 429, {
        "retry-after": "3",
        "set-cookie": "upstream=1",
      }),
    );
    const res = await send(post(rpcCall("getSlot")));
    expect(res.status).toBe(429);
    expect(res.headers.get("retry-after")).toBe("3");
    const cookies = res.headers.getSetCookie();
    expect(cookies).toHaveLength(1);
    expect(cookies[0]).toMatch(/^ds_session=/);
    expect(res.headers.get("cache-control")).toBe("private, no-store");
    expect(await res.json()).toEqual({
      jsonrpc: "2.0",
      error: { code: -32005 },
    });
  });

  it("leaves a well-formed session alone and replaces a malformed one", async () => {
    stubUpstream(() => json({ jsonrpc: "2.0", id: 1, result: 7 }));
    const kept = await send(
      post(rpcCall("getSlot"), {
        cookie: `${SESSION_COOKIE}=${newSessionId()}`,
      }),
    );
    expect(kept.headers.get("set-cookie")).toBeNull();
    const replaced = await send(
      post(rpcCall("getSlot"), { cookie: `${SESSION_COOKIE}=short` }),
    );
    expect(sessionSet(replaced)).not.toBeNull();
  });
});

describe("the provider's key", () => {
  it("appears in no log line, error or response", async () => {
    const lines = captureConsole();
    const bodies: string[] = [];
    const replies: Array<() => Response> = [
      () => json({ jsonrpc: "2.0", id: 1, result: 1 }),
      () => json({ error: "limited" }, 429, { "retry-after": "1" }),
      () => new Response("<html>", { status: 500 }),
      () => {
        throw new TypeError(`fetch failed: ${ENV.RPC_PROVIDER_URL}`);
      },
    ];
    for (const reply of replies) {
      vi.stubGlobal("fetch", async () => reply());
      bodies.push(await visible(await send(post(rpcCall("getSlot")))));
    }
    for (const env of [
      { ...ENV, RPC_PROVIDER_WS_URL: "" },
      { ...ENV, RPC_PROVIDER_ORIGIN: "" },
      { ...ENV, RPC_PROVIDER_URL: `ftp://x/?api-key=${KEY}` },
    ]) {
      bodies.push(await visible(await send(post(rpcCall("getSlot")), env)));
      try {
        rpcProvider(env);
      } catch (e) {
        bodies.push(String(e));
      }
    }
    proxyFlags(ENV);
    expect(lines.some((l) => l.includes("rpc.provider.test"))).toBe(true);
    for (const text of [...lines, ...bodies]) expect(text).not.toContain(KEY);
  });
});

describe("rpcProvider and its flag", () => {
  it("is null with neither URL set", () => {
    expect(rpcProvider({})).toBeNull();
  });

  it("refuses one URL alone, the pair without the origin, and a reference", () => {
    expect(() =>
      rpcProvider({ RPC_PROVIDER_URL: ENV.RPC_PROVIDER_URL }),
    ).toThrow(/together/);
    expect(() =>
      rpcProvider({ RPC_PROVIDER_WS_URL: ENV.RPC_PROVIDER_WS_URL }),
    ).toThrow(/together/);
    expect(() => rpcProvider({ ...ENV, RPC_PROVIDER_ORIGIN: "" })).toThrow(
      /RPC_PROVIDER_ORIGIN/,
    );
    expect(() =>
      rpcProvider({ ...ENV, RPC_PROVIDER_URL: "op://vault/item/url" }),
    ).toThrow(/RPC_PROVIDER_URL holds an unresolved/);
  });

  it("sets the flag with the pair and leaves it off without", () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    expect(proxyFlags(ENV).NEXT_PUBLIC_RPC_PROXY).toBe("1");
    expect(proxyFlags({}).NEXT_PUBLIC_RPC_PROXY).toBe("");
  });

  it("refuses a build still setting the retired browser-visible pair", () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    expect(() =>
      proxyFlags({ NEXT_PUBLIC_PRIMARY_RPC_URL: "https://x.test" }),
    ).toThrow(/NEXT_PUBLIC_PRIMARY_RPC_URL is retired.*RPC_PROVIDER_URL/);
    expect(() =>
      proxyFlags({ NEXT_PUBLIC_PRIMARY_WS_URL: "wss://x.test" }),
    ).toThrow(/RPC_PROVIDER_WS_URL/);
  });
});
