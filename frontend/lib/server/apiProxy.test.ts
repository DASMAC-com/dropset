import { afterEach, describe, expect, it, vi } from "vitest";
import {
  DFLOW_ORDER_UPSTREAM,
  DFLOW_QUOTE_UPSTREAM,
  dflowEndpoint,
  forward,
  JUPITER_SEARCH_UPSTREAM,
  type KeyedUpstream,
  type ProxyRoute,
  proxyFlags,
  relayEnabled,
  serverKey,
} from "./apiProxy";
import { clientLimiter } from "./clientLimit";
import {
  DFLOW_ORDER_ROUTE,
  DFLOW_QUOTE_ROUTE,
  JUPITER_SEARCH_ROUTE,
} from "./proxyQuery";

// A route whose check accepts any query unchanged, so these tests exercise
// forwarding alone; the real checks are tested in proxyQuery.test.ts.
const passThrough = (upstream: KeyedUpstream): ProxyRoute => ({
  upstream,
  validate: async (params) => ({ ok: true, search: params.toString() }),
});

const KEY = "sk-test-0123456789";

type Seen = {
  url: string;
  headers: Record<string, string>;
  redirect: RequestRedirect | undefined;
};

// Stub the upstream fetch: record what the proxy sent, answer with `reply`.
const stubUpstream = (reply: () => Response): Seen[] => {
  const seen: Seen[] = [];
  vi.stubGlobal("fetch", async (input: URL, init?: RequestInit) => {
    seen.push({
      url: input.toString(),
      headers: { ...(init?.headers as Record<string, string>) },
      redirect: init?.redirect,
    });
    return reply();
  });
  return seen;
};

// An upstream that echoes the key back in a header, so the not-echoed
// assertions test the proxy's header allow-list rather than a stub that
// never mentions the key.
const ok = () =>
  new Response(JSON.stringify({ outAmount: "42" }), {
    status: 200,
    headers: {
      "content-type": "application/json",
      "x-ratelimit-limit": "60",
      "x-ratelimit-remaining": "59",
      "x-api-key": KEY,
      "set-cookie": "upstream=1",
    },
  });

const request = (query: string) =>
  new Request(`https://app.test/api/route?${query}`);

// Everything a client can read off the response.
const visible = async (res: Response) =>
  `${[...res.headers.entries()].join(";")}|${await res.text()}`;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("keeps DFlow's routes keyed-only and Jupiter's keyless-capable", () => {
  expect(DFLOW_QUOTE_UPSTREAM.keylessUrl).toBeNull();
  expect(DFLOW_ORDER_UPSTREAM.keylessUrl).toBeNull();
  expect(JUPITER_SEARCH_UPSTREAM.keylessUrl).not.toBeNull();
});

const PROXIES: [string, KeyedUpstream][] = [
  ["DFlow quote", DFLOW_QUOTE_UPSTREAM],
  ["DFlow order", DFLOW_ORDER_UPSTREAM],
  ["Jupiter search", JUPITER_SEARCH_UPSTREAM],
];

describe.each(PROXIES)("%s proxy", (_, upstream) => {
  it("sends the key upstream to the keyed endpoint and never echoes it", async () => {
    const seen = stubUpstream(ok);
    const res = await forward(
      passThrough(upstream),
      request("inputMint=A&amount=7"),
      {
        [upstream.keyVar]: KEY,
      },
    );

    expect(seen).toHaveLength(1);
    expect(seen[0]?.url).toBe(`${upstream.keyedUrl}?inputMint=A&amount=7`);
    expect(seen[0]?.headers["x-api-key"]).toBe(KEY);
    // A redirect would carry the header to another host; it is refused.
    expect(seen[0]?.redirect).toBe("error");
    expect(res.status).toBe(200);
    expect(await visible(res)).not.toContain(KEY);
  });

  it("forwards keyless when it may, and refuses when it is keyed-only", async () => {
    const seen = stubUpstream(ok);
    const res = await forward(passThrough(upstream), request("query=M"), {});

    if (upstream.keylessUrl === null) {
      expect(seen).toHaveLength(0);
      expect(res.status).toBe(500);
      expect(await res.text()).toContain(upstream.keyVar);
      return;
    }
    expect(seen[0]?.url).toBe(`${upstream.keylessUrl}?query=M`);
    expect(seen[0]?.headers).not.toHaveProperty("x-api-key");
    expect(res.status).toBe(200);
  });

  it("refuses an unresolved 1Password reference without calling upstream", async () => {
    const seen = stubUpstream(ok);
    const ref = "op://vault/item/credential";
    const res = await forward(passThrough(upstream), request("query=M"), {
      [upstream.keyVar]: ref,
    });

    expect(seen).toHaveLength(0);
    expect(res.status).toBe(500);
    const body = await res.text();
    expect(body).toContain(upstream.keyVar);
    expect(body).not.toContain(ref);
  });
});

describe("forward", () => {
  it("passes a 429 through with its rate-limit headers and drops the rest", async () => {
    stubUpstream(
      () =>
        new Response('{"msg":"rate limited"}', {
          status: 429,
          headers: {
            "content-type": "application/json; charset=utf-8",
            "x-ratelimit-limit": "60",
            "x-ratelimit-remaining": "0",
            "set-cookie": "upstream=1",
          },
        }),
    );
    const res = await forward(
      passThrough(DFLOW_QUOTE_UPSTREAM),
      request("amount=1"),
      { DFLOW_API_KEY: KEY },
    );

    expect(res.status).toBe(429);
    expect(res.headers.get("x-ratelimit-remaining")).toBe("0");
    expect(res.headers.get("set-cookie")).toBeNull();
    expect(await res.json()).toEqual({ msg: "rate limited" });
  });

  it("adds nosniff to a JSON upstream response", async () => {
    stubUpstream(ok);
    const res = await forward(
      passThrough(JUPITER_SEARCH_UPSTREAM),
      request("query=M"),
      {},
    );

    expect(res.headers.get("content-type")).toBe("application/json");
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
  });

  it("passes a bodiless status through without a body", async () => {
    stubUpstream(() => new Response(null, { status: 204 }));
    const res = await forward(
      passThrough(JUPITER_SEARCH_UPSTREAM),
      request("query=M"),
      {},
    );

    expect(res.status).toBe(204);
    expect(await res.text()).toBe("");
  });

  it("checks the query before reading the key", async () => {
    stubUpstream(ok);
    const route: ProxyRoute = {
      upstream: JUPITER_SEARCH_UPSTREAM,
      validate: async () => ({ ok: false, msg: "bad query" }),
    };
    const res = await forward(route, request("query=M"), {
      JUPITER_API_KEY: "op://vault/item/credential",
    });

    expect(res.status).toBe(400);
  });

  it("answers a non-JSON 2xx with a 502", async () => {
    stubUpstream(
      () =>
        new Response("<html></html>", {
          status: 200,
          headers: { "content-type": "text/html" },
        }),
    );
    const res = await forward(
      passThrough(JUPITER_SEARCH_UPSTREAM),
      request("query=M"),
      {},
    );

    expect(res.status).toBe(502);
    expect((await res.json()).msg).toContain("non-JSON");
  });

  it("replaces a non-JSON upstream error body under the same status", async () => {
    const page = "<script>alert(1)</script>";
    stubUpstream(
      () =>
        new Response(page, {
          status: 429,
          headers: { "content-type": "text/html" },
        }),
    );
    const res = await forward(
      passThrough(JUPITER_SEARCH_UPSTREAM),
      request("query=M"),
      {},
    );

    expect(res.status).toBe(429);
    expect(res.headers.get("content-type")).toBe("application/json");
    const body = await res.text();
    expect(body).not.toContain(page);
    expect(JSON.parse(body).msg).toContain("non-JSON");
  });

  it("forwards the query the route's check rebuilt, not the caller's", async () => {
    const seen = stubUpstream(ok);
    const route: ProxyRoute = {
      upstream: JUPITER_SEARCH_UPSTREAM,
      validate: async () => ({ ok: true, search: "query=REBUILT" }),
    };
    await forward(route, request("query=M&extra=1"), {});

    expect(seen[0]?.url).toBe(
      `${JUPITER_SEARCH_UPSTREAM.keylessUrl}?query=REBUILT`,
    );
  });

  it("answers a refused query with a 400 and never calls upstream", async () => {
    const seen = stubUpstream(ok);
    const route: ProxyRoute = {
      upstream: JUPITER_SEARCH_UPSTREAM,
      validate: async () => ({ ok: false, msg: "bad query" }),
    };
    const res = await forward(route, request("query=M"), {
      JUPITER_API_KEY: KEY,
    });

    expect(seen).toHaveLength(0);
    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({ msg: "bad query" });
  });

  it.each([
    ["HEAD", {}, 405],
    ["GET", { "sec-fetch-site": "cross-site" }, 403],
    ["GET", { "sec-fetch-site": "same-site" }, 403],
    // The route opened from the address bar: the app only fetches it.
    ["GET", { "sec-fetch-site": "none" }, 403],
  ])("refuses %s with %o without calling upstream", async (method, headers, status) => {
    const seen = stubUpstream(ok);
    const res = await forward(
      passThrough(JUPITER_SEARCH_UPSTREAM),
      new Request("https://app.test/api/route?query=M", { method, headers }),
      { JUPITER_API_KEY: KEY },
    );

    expect(seen).toHaveLength(0);
    expect(res.status).toBe(status);
  });

  it("forwards a same-origin browser request", async () => {
    const seen = stubUpstream(ok);
    const res = await forward(
      passThrough(JUPITER_SEARCH_UPSTREAM),
      new Request("https://app.test/api/route?query=M", {
        headers: { "sec-fetch-site": "same-origin" },
      }),
      {},
    );

    expect(seen).toHaveLength(1);
    expect(res.status).toBe(200);
  });

  it("answers a caller over its limit with a 429 the app reads as DFlow's", async () => {
    const seen = stubUpstream(ok);
    const validate = vi.fn(passThrough(DFLOW_QUOTE_UPSTREAM).validate);
    const route: ProxyRoute = {
      upstream: DFLOW_QUOTE_UPSTREAM,
      validate,
      limiter: clientLimiter({
        person: { capacity: 2, refillPerSec: 0.25 },
        room: { capacity: 20, refillPerSec: 2.5 },
      }),
    };
    const from = (ip: string) =>
      new Request("https://app.test/api/route?amount=1", {
        headers: { "x-forwarded-for": `${ip}, 10.0.0.1` },
      });
    const env = { DFLOW_API_KEY: KEY };

    expect((await forward(route, from("1.1.1.1"), env)).status).toBe(200);
    expect((await forward(route, from("1.1.1.1"), env)).status).toBe(200);
    const refused = await forward(route, from("1.1.1.1"), env);

    // Refused before its query is checked, so it costs no validation either.
    expect(validate).toHaveBeenCalledTimes(2);
    expect(seen).toHaveLength(2);
    expect(refused.status).toBe(429);
    expect(refused.headers.get("retry-after")).toBe("4");
    expect(refused.headers.get("x-content-type-options")).toBe("nosniff");
    // No x-ratelimit-* of its own: those describe DFlow's bucket, which
    // lib/dflow/rateLimitBudget.ts tracks.
    expect(refused.headers.get("x-ratelimit-remaining")).toBeNull();
    expect(await refused.json()).toEqual({
      msg: "Too many requests; retry in 4s",
    });
    // Keyed on the caller, not the server: another address is unaffected.
    expect((await forward(route, from("2.2.2.2"), env)).status).toBe(200);
  });

  it("gives each keyed route its own limiter", () => {
    const limiters = [
      DFLOW_QUOTE_ROUTE,
      DFLOW_ORDER_ROUTE,
      JUPITER_SEARCH_ROUTE,
    ].map((route) => route.limiter);
    for (const limiter of limiters) expect(limiter).toBeDefined();
    expect(new Set(limiters).size).toBe(limiters.length);
  });

  it("holds a Jupiter caller to 10 back to back, then one per 2 s", () => {
    const limiter = JUPITER_SEARCH_ROUTE.limiter;
    const caller = new Request("https://app.test/api/route", {
      headers: { "x-real-ip": "3.3.3.3" },
    });
    for (let i = 0; i < 10; i++) expect(limiter?.take(caller, 0)).toBeNull();
    expect(limiter?.take(caller, 0)).toBe(2);
    expect(limiter?.take(caller, 2000)).toBeNull();
  });

  it("marks only a JSON 200 shareable, and sets no cookie", async () => {
    const cached: ProxyRoute = {
      ...passThrough(JUPITER_SEARCH_UPSTREAM),
      cacheControl: "public, s-maxage=10",
    };
    stubUpstream(ok);
    const hit = await forward(cached, request("query=M"), {});
    expect(hit.headers.get("cache-control")).toBe("public, s-maxage=10");
    expect(hit.headers.get("set-cookie")).toBeNull();

    for (const reply of [
      () => Response.json({ msg: "slow down" }, { status: 429 }),
      () => Response.json([], { status: 203 }),
      () =>
        new Response("<html>", { headers: { "content-type": "text/html" } }),
    ]) {
      stubUpstream(reply);
      const res = await forward(cached, request("query=M"), {});
      expect(res.headers.get("cache-control")).toBeNull();
    }
    // A refusal of the proxy's own is never marked either.
    const refused = await forward(
      { ...cached, validate: async () => ({ ok: false, msg: "no" }) },
      request("query=M"),
      {},
    );
    expect(refused.headers.get("cache-control")).toBeNull();
  });

  it("marks the real Jupiter route's 200 for the shared cache", async () => {
    stubUpstream(() => Response.json([]));
    // Its own address, so the route's module-level buckets stay apart from
    // every other test's.
    const res = await forward(
      JUPITER_SEARCH_ROUTE,
      new Request(
        "https://app.test/api/route?query=EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        { headers: { "x-real-ip": "4.4.4.4" } },
      ),
      {},
    );
    expect(res.headers.get("cache-control")).toBe(
      "public, s-maxage=10, stale-while-revalidate=20",
    );
  });

  it("answers a network failure with a 502 naming the host only", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("fetch failed");
    });
    const res = await forward(
      passThrough(DFLOW_ORDER_UPSTREAM),
      request("amount=1"),
      { DFLOW_API_KEY: KEY },
    );

    expect(res.status).toBe(502);
    const body = await res.text();
    expect(body).toContain("refused redirect reaching quote-api.dflow.net");
    expect(body).not.toContain(KEY);
  });
});

describe("serverKey", () => {
  it("treats blank as unset and trims a value", () => {
    expect(serverKey("K", {})).toBeNull();
    expect(serverKey("K", { K: "  " })).toBeNull();
    expect(serverKey("K", { K: ` ${KEY} ` })).toBe(KEY);
  });
});

describe("dflowEndpoint", () => {
  const PROD_BUILD = { NODE_ENV: "production" };

  it("defaults to dev outside a mainnet production build", () => {
    expect(dflowEndpoint({})).toBe("dev");
    expect(dflowEndpoint({ NODE_ENV: "development" })).toBe("dev");
    expect(
      dflowEndpoint({ ...PROD_BUILD, NEXT_PUBLIC_CLUSTER: "localnet" }),
    ).toBe("dev");
  });

  it("refuses a mainnet production build that names no endpoint", () => {
    expect(() => dflowEndpoint(PROD_BUILD)).toThrow(/DFLOW_ENDPOINT is unset/);
    expect(() =>
      dflowEndpoint({ ...PROD_BUILD, NEXT_PUBLIC_CLUSTER: "mainnet" }),
    ).toThrow(/DFLOW_ENDPOINT is unset/);
    // A key alone no longer selects the production endpoint.
    expect(() => dflowEndpoint({ ...PROD_BUILD, DFLOW_API_KEY: KEY })).toThrow(
      /DFLOW_ENDPOINT is unset/,
    );
  });

  it("keeps dev keyless even with a key set", () => {
    expect(
      dflowEndpoint({
        ...PROD_BUILD,
        DFLOW_ENDPOINT: "dev",
        DFLOW_API_KEY: KEY,
      }),
    ).toBe("dev");
  });

  it("requires the key on the production endpoint", () => {
    expect(() =>
      dflowEndpoint({ ...PROD_BUILD, DFLOW_ENDPOINT: "production" }),
    ).toThrow(/requires DFLOW_API_KEY/);
    expect(() =>
      dflowEndpoint({ DFLOW_ENDPOINT: "production", DFLOW_API_KEY: " " }),
    ).toThrow(/requires DFLOW_API_KEY/);
    expect(
      dflowEndpoint({
        ...PROD_BUILD,
        DFLOW_ENDPOINT: " production ",
        DFLOW_API_KEY: KEY,
      }),
    ).toBe("production");
  });

  it("refuses a URL override on the production endpoint", () => {
    const prod = { DFLOW_ENDPOINT: "production", DFLOW_API_KEY: KEY };
    expect(() =>
      dflowEndpoint({ ...prod, NEXT_PUBLIC_DFLOW_QUOTE_URL: "https://x.test" }),
    ).toThrow(/refuses NEXT_PUBLIC_DFLOW_QUOTE_URL/);
    expect(() =>
      dflowEndpoint({ ...prod, NEXT_PUBLIC_DFLOW_ORDER_URL: "https://x.test" }),
    ).toThrow(/refuses NEXT_PUBLIC_DFLOW_ORDER_URL/);
    expect(
      dflowEndpoint({
        DFLOW_ENDPOINT: "dev",
        NEXT_PUBLIC_DFLOW_QUOTE_URL: "https://x.test",
      }),
    ).toBe("dev");
  });

  it("treats a blank selector as unset", () => {
    expect(dflowEndpoint({ DFLOW_ENDPOINT: "  " })).toBe("dev");
    expect(() =>
      dflowEndpoint({ ...PROD_BUILD, DFLOW_ENDPOINT: "  " }),
    ).toThrow(/DFLOW_ENDPOINT is unset/);
  });

  it("refuses an unresolved key reference under every selection", () => {
    const ref = "op://vault/item/credential";
    for (const selection of [{}, { DFLOW_ENDPOINT: "dev" }]) {
      expect(() => dflowEndpoint({ ...selection, DFLOW_API_KEY: ref })).toThrow(
        /DFLOW_API_KEY holds an unresolved 1Password reference/,
      );
    }
    expect(() =>
      dflowEndpoint({ DFLOW_ENDPOINT: "production", DFLOW_API_KEY: ref }),
    ).toThrow(/DFLOW_API_KEY holds an unresolved 1Password reference/);
  });

  it("names both overrides, and ignores blank ones", () => {
    const prod = { DFLOW_ENDPOINT: "production", DFLOW_API_KEY: KEY };
    expect(() =>
      dflowEndpoint({
        ...prod,
        NEXT_PUBLIC_DFLOW_QUOTE_URL: "https://x.test",
        NEXT_PUBLIC_DFLOW_ORDER_URL: "https://x.test",
      }),
    ).toThrow(/NEXT_PUBLIC_DFLOW_QUOTE_URL and NEXT_PUBLIC_DFLOW_ORDER_URL/);
    expect(dflowEndpoint({ ...prod, NEXT_PUBLIC_DFLOW_QUOTE_URL: " " })).toBe(
      "production",
    );
  });

  it("refuses an unknown endpoint", () => {
    expect(() => dflowEndpoint({ DFLOW_ENDPOINT: "prod" })).toThrow(
      /production or dev/,
    );
  });
});

describe("relayEnabled", () => {
  const PROVIDER = {
    RPC_PROVIDER_URL: `https://rpc.provider.test/?api-key=${KEY}`,
    RPC_PROVIDER_WS_URL: `wss://rpc.provider.test/?api-key=${KEY}`,
    RPC_PROVIDER_ORIGIN: "https://dropset.test",
  };

  it("is off unless RPC_RELAY is 1, and on only with the provider", () => {
    expect(relayEnabled({})).toBe(false);
    expect(relayEnabled(PROVIDER)).toBe(false);
    expect(relayEnabled({ ...PROVIDER, RPC_RELAY: "1" })).toBe(true);
    expect(() => relayEnabled({ RPC_RELAY: "1" })).toThrow(
      /RPC_RELAY=1 requires RPC_PROVIDER_URL/,
    );
    expect(() => relayEnabled({ ...PROVIDER, RPC_RELAY: "yes" })).toThrow(
      /must be 1 or unset/,
    );
  });

  it("sets the browser's relay flag", () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    expect(proxyFlags(PROVIDER).NEXT_PUBLIC_RPC_RELAY).toBe("");
    expect(
      proxyFlags({ ...PROVIDER, RPC_RELAY: "1" }).NEXT_PUBLIC_RPC_RELAY,
    ).toBe("1");
  });
});

describe("proxyFlags", () => {
  it("routes DFlow by its endpoint and Jupiter by its key", () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    expect(proxyFlags({})).toEqual({
      NEXT_PUBLIC_DFLOW_PROXY: "",
      NEXT_PUBLIC_JUPITER_PROXY: "",
      NEXT_PUBLIC_RPC_PROXY: "",
      NEXT_PUBLIC_RPC_RELAY: "",
    });
    expect(proxyFlags({ DFLOW_API_KEY: KEY })).toMatchObject({
      NEXT_PUBLIC_DFLOW_PROXY: "",
      NEXT_PUBLIC_JUPITER_PROXY: "",
    });
    expect(
      proxyFlags({ DFLOW_ENDPOINT: "production", DFLOW_API_KEY: KEY }),
    ).toMatchObject({
      NEXT_PUBLIC_DFLOW_PROXY: "1",
      NEXT_PUBLIC_JUPITER_PROXY: "",
    });
    expect(proxyFlags({ JUPITER_API_KEY: KEY })).toMatchObject({
      NEXT_PUBLIC_DFLOW_PROXY: "",
      NEXT_PUBLIC_JUPITER_PROXY: "1",
    });
  });

  it("fails on a refused DFlow selection", () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    expect(() => proxyFlags({ NODE_ENV: "production" })).toThrow(
      /DFLOW_ENDPOINT/,
    );
  });

  it("refuses Jupiter's override on a keyed mainnet production build", () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const build = {
      NODE_ENV: "production",
      DFLOW_ENDPOINT: "dev",
      NEXT_PUBLIC_JUPITER_SEARCH_URL: "https://staging.test/search",
    };
    expect(() => proxyFlags({ ...build, JUPITER_API_KEY: KEY })).toThrow(
      /NEXT_PUBLIC_JUPITER_SEARCH_URL/,
    );
    // Kept without the key, on localnet, and in a dev build.
    expect(proxyFlags(build).NEXT_PUBLIC_JUPITER_PROXY).toBe("");
    for (const env of [
      { ...build, JUPITER_API_KEY: KEY, NEXT_PUBLIC_CLUSTER: "localnet" },
      { ...build, JUPITER_API_KEY: KEY, NODE_ENV: "development" },
    ]) {
      expect(proxyFlags(env).NEXT_PUBLIC_JUPITER_PROXY).toBe("1");
    }
  });

  it("logs hostnames, never the key", () => {
    const log = vi.spyOn(console, "log").mockImplementation(() => {});
    proxyFlags({
      DFLOW_ENDPOINT: "production",
      DFLOW_API_KEY: KEY,
      JUPITER_API_KEY: KEY,
    });
    const lines = log.mock.calls.flat().join("\n");
    expect(lines).toContain(
      "keyed, via the route handler to quote-api.dflow.net",
    );
    expect(lines).toContain("api.jup.ag");
    expect(lines).not.toContain(KEY);
  });

  it("refuses an unresolved reference at startup", () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    expect(() =>
      proxyFlags({ JUPITER_API_KEY: "op://vault/item/credential" }),
    ).toThrow(/JUPITER_API_KEY/);
  });
});
