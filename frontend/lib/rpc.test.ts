import {
  type RpcTransport,
  SOLANA_ERROR__RPC__TRANSPORT_HTTP_ERROR,
  SolanaError,
} from "@solana/kit";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  assertEndpointMatchesCluster,
  ClusterMismatchError,
  createClusterGate,
  createFailoverTransport,
  createMethodRouter,
  endpointHost,
  genesisMatchesCluster,
  MAINNET_GENESIS_HASH,
} from "./rpc";
import {
  createBreaker,
  createBreakerTransport,
  RpcPausedError,
} from "./rpcBreaker";

const httpError = (statusCode: number) =>
  new SolanaError(SOLANA_ERROR__RPC__TRANSPORT_HTTP_ERROR, {
    headers: new Headers(),
    message: "",
    statusCode,
  });

const ok = (label: string) =>
  vi.fn(async () => ({ result: label })) as unknown as RpcTransport &
    ReturnType<typeof vi.fn>;
const failing = () =>
  vi.fn(async () => {
    throw new Error("HTTP 429");
  }) as unknown as RpcTransport & ReturnType<typeof vi.fn>;
const call = (transport: RpcTransport, signal?: AbortSignal) =>
  transport({ payload: { method: "getSlot" }, signal });

describe("failover transport", () => {
  it("serves from the primary while it answers", async () => {
    const primary = ok("primary");
    const fallback = ok("fallback");
    const t = createFailoverTransport(primary, fallback);
    await expect(call(t)).resolves.toEqual({ result: "primary" });
    expect(fallback).not.toHaveBeenCalled();
  });

  it("retries a failed call on the fallback", async () => {
    const primary = failing();
    const fallback = ok("fallback");
    const onFailover = vi.fn();
    const t = createFailoverTransport(primary, fallback, { onFailover });
    await expect(call(t)).resolves.toEqual({ result: "fallback" });
    expect(onFailover).toHaveBeenCalledOnce();
  });

  it("skips the primary while its breaker is open, and returns once it closes", async () => {
    let clock = 0;
    let primaryUp = false;
    const rawPrimary = vi.fn(async () => {
      if (!primaryUp) throw httpError(429);
      return { result: "primary" };
    }) as unknown as RpcTransport & ReturnType<typeof vi.fn>;
    const breaker = createBreaker("https://primary.test", {
      curve: { baseMs: 2_000, capMs: 60_000 },
      now: () => clock,
      random: () => 1,
    });
    const fallback = ok("fallback");
    const onFailover = vi.fn();
    const t = createFailoverTransport(
      createBreakerTransport(breaker, rawPrimary),
      fallback,
      { onFailover },
    );

    await expect(call(t)).resolves.toEqual({ result: "fallback" });
    await expect(call(t)).resolves.toEqual({ result: "fallback" });
    // The open breaker refused the second call locally: nothing sent, and
    // nothing to report.
    expect(rawPrimary).toHaveBeenCalledOnce();
    expect(onFailover).toHaveBeenCalledOnce();

    clock = 2_000;
    primaryUp = true;
    await expect(call(t)).resolves.toEqual({ result: "primary" });
    expect(breaker.state()).toBe("closed");
  });

  it("pauses the app once both breakers are open", async () => {
    const pausedSide = () => {
      const breaker = createBreaker("https://side.test", { random: () => 1 });
      breaker.record("blocked");
      return createBreakerTransport(breaker, ok("never"));
    };
    const t = createFailoverTransport(pausedSide(), pausedSide());
    await expect(call(t)).rejects.toBeInstanceOf(RpcPausedError);
  });

  it("does not retry a call the caller aborted", async () => {
    const abort = new AbortController();
    const primary = vi.fn(async () => {
      abort.abort();
      throw new Error("aborted");
    }) as unknown as RpcTransport;
    const fallback = ok("fallback");
    const t = createFailoverTransport(primary, fallback);
    await expect(call(t, abort.signal)).rejects.toThrow("aborted");
    expect(fallback).not.toHaveBeenCalled();
  });
});

describe("endpoint checks", () => {
  it("refuses a mainnet build on a loopback endpoint", () => {
    for (const url of [
      "http://127.0.0.1:8899",
      "http://localhost:8899",
      "http://[::1]:8899",
      "http://0.0.0.0:8899",
    ]) {
      expect(() =>
        assertEndpointMatchesCluster("NEXT_PUBLIC_RPC_URL", url, "mainnet"),
      ).toThrow(/NEXT_PUBLIC_RPC_URL/);
    }
  });

  it("accepts a remote mainnet endpoint and any localnet endpoint", () => {
    expect(() =>
      assertEndpointMatchesCluster(
        "NEXT_PUBLIC_RPC_URL",
        "https://solana-rpc.publicnode.com",
        "mainnet",
      ),
    ).not.toThrow();
    expect(() =>
      assertEndpointMatchesCluster(
        "NEXT_PUBLIC_RPC_URL",
        "http://192.168.1.20:8899",
        "localnet",
      ),
    ).not.toThrow();
  });

  it("names a provider by host, never by its keyed URL", () => {
    expect(
      endpointHost("https://mainnet.helius-rpc.com/?api-key=secret-key"),
    ).toBe("mainnet.helius-rpc.com");
  });

  it("matches genesis to the cluster", () => {
    expect(genesisMatchesCluster(MAINNET_GENESIS_HASH, "mainnet")).toBe(true);
    expect(genesisMatchesCluster("FreshLocalGenesis1111", "mainnet")).toBe(
      false,
    );
    expect(genesisMatchesCluster("FreshLocalGenesis1111", "localnet")).toBe(
      true,
    );
    expect(genesisMatchesCluster(MAINNET_GENESIS_HASH, "localnet")).toBe(false);
  });
});

describe("cluster gate", () => {
  const PRIMARY = "https://primary.test";
  const FALLBACK = "https://fallback.test";
  // An endpoint serving `genesis`, answering any other call with `label`.
  const chain = (genesis: string, label: string) =>
    vi.fn(async ({ payload }: Parameters<RpcTransport>[0]) => {
      const { id, method } = payload as { id: string; method: string };
      return method === "getGenesisHash"
        ? { jsonrpc: "2.0", id, result: genesis }
        : { result: label };
    }) as unknown as RpcTransport & ReturnType<typeof vi.fn>;
  const genesisReads = (t: ReturnType<typeof vi.fn>) =>
    t.mock.calls.filter(
      ([config]) =>
        (config as { payload: { method: string } }).payload.method ===
        "getGenesisHash",
    ).length;
  const quiet = () => vi.spyOn(console, "error").mockImplementation(() => {});

  it("checks each endpoint once, then serves through it", async () => {
    const gate = createClusterGate("mainnet");
    const raw = chain(MAINNET_GENESIS_HASH, "ok");
    const t = gate.guard(PRIMARY, raw);
    expect(gate.status()).toBe("pending");
    await expect(call(t)).resolves.toEqual({ result: "ok" });
    await call(t);
    expect(genesisReads(raw)).toBe(1);
    expect(gate.status()).toBe("verified");
  });

  it("refuses a primary on another chain and fails over to the fallback", async () => {
    const error = quiet();
    const gate = createClusterGate("mainnet");
    const t = createFailoverTransport(
      gate.guard(PRIMARY, chain("DevnetGenesis1111", "devnet")),
      gate.guard(FALLBACK, chain(MAINNET_GENESIS_HASH, "mainnet")),
    );
    await expect(call(t)).resolves.toEqual({ result: "mainnet" });
    expect(gate.status()).toBe("verified");
    error.mockRestore();
  });

  it("refuses a fallback on another chain rather than failing over to it", async () => {
    const error = quiet();
    const gate = createClusterGate("mainnet");
    const fallback = chain("DevnetGenesis1111", "devnet");
    const t = createFailoverTransport(
      failing(),
      gate.guard(FALLBACK, fallback),
    );
    await expect(call(t)).rejects.toBeInstanceOf(ClusterMismatchError);
    expect(fallback).toHaveBeenCalledOnce();
    error.mockRestore();
  });

  it("reads mismatch only once every endpoint has answered another chain", async () => {
    const error = quiet();
    const gate = createClusterGate("mainnet");
    const listener = vi.fn();
    gate.subscribe(listener);
    const primary = gate.guard(PRIMARY, chain("DevnetGenesis1111", "a"));
    const fallback = gate.guard(FALLBACK, chain("DevnetGenesis1111", "b"));
    await expect(call(primary)).rejects.toBeInstanceOf(ClusterMismatchError);
    expect(gate.status()).toBe("pending");
    await expect(call(fallback)).rejects.toBeInstanceOf(ClusterMismatchError);
    expect(gate.status()).toBe("mismatch");
    expect(listener).toHaveBeenCalledTimes(2);
    expect(error).toHaveBeenCalledTimes(2);
    error.mockRestore();
  });

  it("asks again after an unreadable genesis", async () => {
    const gate = createClusterGate("mainnet");
    let up = false;
    const raw = vi.fn(async (config: Parameters<RpcTransport>[0]) => {
      if (!up) throw new Error("HTTP 503");
      return chain(MAINNET_GENESIS_HASH, "ok")(config);
    }) as unknown as RpcTransport;
    const t = gate.guard(PRIMARY, raw);
    await expect(call(t)).rejects.toThrow("HTTP 503");
    expect(gate.status()).toBe("pending");
    up = true;
    await expect(call(t)).resolves.toEqual({ result: "ok" });
    expect(gate.status()).toBe("verified");
  });

  it("probes every guarded endpoint without app traffic", async () => {
    const gate = createClusterGate("localnet");
    const raw = chain("FreshLocalGenesis1111", "ok");
    gate.guard(PRIMARY, raw);
    gate.probe();
    await vi.waitFor(() => expect(gate.status()).toBe("verified"));
    expect(genesisReads(raw)).toBe(1);
    expect(gate.verified(PRIMARY)).toBe(true);
  });

  it("shares one genesis read between concurrent first calls", async () => {
    const gate = createClusterGate("mainnet");
    const raw = chain(MAINNET_GENESIS_HASH, "ok");
    const t = gate.guard(PRIMARY, raw);
    await Promise.all([call(t), call(t), call(t)]);
    expect(genesisReads(raw)).toBe(1);
  });

  it("gives up on a genesis read that never answers, then asks again", async () => {
    const gate = createClusterGate("mainnet", { timeoutMs: 20 });
    let hang = true;
    const raw = vi.fn(async (config: Parameters<RpcTransport>[0]) =>
      hang ? new Promise(() => {}) : chain(MAINNET_GENESIS_HASH, "ok")(config),
    ) as unknown as RpcTransport;
    const t = gate.guard(PRIMARY, raw);
    await expect(call(t)).rejects.toThrow();
    hang = false;
    await expect(call(t)).resolves.toEqual({ result: "ok" });
  });

  it("lets a caller abort a call still waiting on the genesis read", async () => {
    const gate = createClusterGate("mainnet");
    const raw = vi.fn(() => new Promise(() => {})) as unknown as RpcTransport;
    const abort = new AbortController();
    const pending = call(gate.guard(PRIMARY, raw), abort.signal);
    abort.abort(new Error("caller gave up"));
    await expect(pending).rejects.toThrow("caller gave up");
  });

  it("re-asks on its own while subscribed and pending, and stops after", async () => {
    vi.useFakeTimers();
    const gate = createClusterGate("mainnet", { retryMs: 1000 });
    let up = false;
    const raw = vi.fn(async (config: Parameters<RpcTransport>[0]) => {
      if (!up) throw new Error("HTTP 503");
      return chain(MAINNET_GENESIS_HASH, "ok")(config);
    }) as unknown as RpcTransport & ReturnType<typeof vi.fn>;
    gate.guard(PRIMARY, raw);
    const unsubscribe = gate.subscribe(() => {});
    try {
      await vi.advanceTimersByTimeAsync(0);
      expect(raw).toHaveBeenCalledTimes(1);
      up = true;
      await vi.advanceTimersByTimeAsync(1000);
      expect(gate.status()).toBe("verified");
      await vi.advanceTimersByTimeAsync(5000);
      expect(raw).toHaveBeenCalledTimes(2);
    } finally {
      unsubscribe();
      vi.useRealTimers();
    }
  });

  it("probes on the backoff curve, and at once when a breaker closes", async () => {
    vi.useFakeTimers();
    const recovered = new Set<() => void>();
    const gate = createClusterGate("mainnet", {
      retryMs: 1000,
      capMs: () => 4000,
      random: () => 1,
      onRecovered: (fn) => {
        recovered.add(fn);
        return () => recovered.delete(fn);
      },
    });
    let up = false;
    const raw = vi.fn(async (config: Parameters<RpcTransport>[0]) => {
      if (!up) throw new Error("HTTP 503");
      return chain(MAINNET_GENESIS_HASH, "ok")(config);
    }) as unknown as RpcTransport & ReturnType<typeof vi.fn>;
    gate.guard(PRIMARY, raw);
    const unsubscribe = gate.subscribe(() => {});
    try {
      // Probes at 0, then after waits of 1, 2, 4 and 4 (the cap) seconds.
      const seen: number[] = [];
      const start = Date.now();
      for (const at of [0, 1000, 3000, 7000, 11000]) {
        await vi.advanceTimersByTimeAsync(at - Date.now() + start);
        seen.push(raw.mock.calls.length);
      }
      expect(seen).toEqual([1, 2, 3, 4, 5]);
      await vi.advanceTimersByTimeAsync(3999);
      expect(raw).toHaveBeenCalledTimes(5);
      // A breaker closing is the endpoint answering again: probe now.
      up = true;
      for (const fn of recovered) fn();
      await vi.advanceTimersByTimeAsync(0);
      expect(raw).toHaveBeenCalledTimes(6);
      expect(gate.status()).toBe("verified");
      expect(recovered.size).toBe(0);
    } finally {
      unsubscribe();
      vi.useRealTimers();
    }
  });

  it("sends no genesis read while the endpoint's breaker is open", async () => {
    const gate = createClusterGate("mainnet");
    const raw = chain(MAINNET_GENESIS_HASH, "ok");
    const breaker = createBreaker(PRIMARY, { random: () => 1 });
    breaker.record("blocked");
    const t = gate.guard(PRIMARY, createBreakerTransport(breaker, raw));
    await expect(call(t)).rejects.toBeInstanceOf(RpcPausedError);
    await expect(call(t)).rejects.toBeInstanceOf(RpcPausedError);
    expect(raw).not.toHaveBeenCalled();
    // The failed check was forgotten, not pinned: still pending.
    expect(gate.status()).toBe("pending");
  });
});

describe("method router", () => {
  it("sends a listed method to one side and any other to the other", async () => {
    const listed = ok("route");
    const unlisted = ok("public");
    const t = createMethodRouter(listed, unlisted, new Set(["getSlot"]));
    await expect(call(t)).resolves.toEqual({ result: "route" });
    await expect(
      t({ payload: { method: "getTokenLargestAccounts" } }),
    ).resolves.toEqual({ result: "public" });
    expect(listed).toHaveBeenCalledTimes(1);
    expect(unlisted).toHaveBeenCalledTimes(1);
  });
});

// The wiring the gate's claim rests on: both sides of the app runtime are
// guarded, so neither can serve a read from another chain. The keyed route is
// the primary, at its absolute URL on the page's origin.
describe("app runtime", () => {
  const ROUTE = "https://app.test/api/rpc";
  const FALLBACK = "https://fallback.test";
  type Fake = (method: string) => unknown;
  const runtimeWith = async (
    genesis: Record<string, string>,
    { proxy = true, fail = {} as Record<string, Fake> } = {},
  ) => {
    vi.resetModules();
    vi.stubGlobal("window", { location: { href: "https://app.test/swap" } });
    vi.stubEnv("NEXT_PUBLIC_RPC_URL", FALLBACK);
    vi.stubEnv("NEXT_PUBLIC_WS_URL", "wss://fallback.test");
    vi.stubEnv("NEXT_PUBLIC_RPC_PROXY", proxy ? "1" : "");
    const sent: string[] = [];
    vi.doMock("@solana/kit", async (original) => ({
      ...(await original<typeof import("@solana/kit")>()),
      createDefaultRpcTransport: ({ url }: { url: string }) =>
        (async ({ payload }: { payload: { id: string; method: string } }) => {
          sent.push(`${url} ${payload.method}`);
          fail[url]?.(payload.method);
          return payload.method === "getGenesisHash"
            ? { jsonrpc: "2.0", id: payload.id, result: genesis[url] }
            : {
                jsonrpc: "2.0",
                id: payload.id,
                result: { context: { slot: 1n }, value: url },
              };
        }) as unknown as RpcTransport,
    }));
    const { createAppRuntime } = await import("./rpc");
    return { runtime: createAppRuntime(), sent };
  };
  const balance = async (runtime: Awaited<ReturnType<typeof runtimeWith>>) =>
    (
      (await runtime.runtime.rpc
        .getBalance("11111111111111111111111111111111" as never)
        .send()) as unknown as { value: string }
    ).value;
  const served = async (genesis: Record<string, string>) =>
    balance(await runtimeWith(genesis));
  const mainnet = {
    [ROUTE]: MAINNET_GENESIS_HASH,
    [FALLBACK]: MAINNET_GENESIS_HASH,
  };

  afterEach(() => {
    vi.doUnmock("@solana/kit");
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("serves a listed method through the keyed route", async () => {
    await expect(served(mainnet)).resolves.toBe(ROUTE);
  });

  it("sends an unlisted method to the public endpoint, never the route", async () => {
    const app = await runtimeWith(mainnet);
    await app.runtime.rpc.getVersion().send();
    expect(app.sent).toContain(`${FALLBACK} getVersion`);
    expect(app.sent.filter((s) => s.startsWith(ROUTE))).toEqual([]);
  });

  it("runs on the public endpoint alone with the route off", async () => {
    const app = await runtimeWith(mainnet, { proxy: false });
    await expect(balance(app)).resolves.toBe(FALLBACK);
    expect(app.sent.filter((s) => s.startsWith(ROUTE))).toEqual([]);
  });

  it("opens the route's breaker on a 429 and fails over", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const app = await runtimeWith(mainnet, {
      fail: {
        [ROUTE]: (method) => {
          if (method === "getBalance") throw httpError(429);
        },
      },
    });
    await expect(balance(app)).resolves.toBe(FALLBACK);
    const before = app.sent.length;
    // Open: the second call goes to the fallback with nothing sent to the
    // route.
    await expect(balance(app)).resolves.toBe(FALLBACK);
    expect(app.sent.slice(before)).toEqual([`${FALLBACK} getBalance`]);
    warn.mockRestore();
  });

  it("serves from the fallback when the route is on another chain", async () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    await expect(
      served({
        [ROUTE]: "DevnetGenesis1111",
        [FALLBACK]: MAINNET_GENESIS_HASH,
      }),
    ).resolves.toBe(FALLBACK);
    error.mockRestore();
    warn.mockRestore();
  });

  it("refuses when both sides are on another chain", async () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    await expect(
      served({ [ROUTE]: "DevnetGenesis1111", [FALLBACK]: "DevnetGenesis1111" }),
    ).rejects.toThrow(/does not serve/);
    error.mockRestore();
    warn.mockRestore();
  });
});

// The subscriptions take one socket, the keyed relay or the public one, and
// wait on the verdict of the RPC endpoint reaching the same provider.
describe("subscriptions endpoint", () => {
  const load = async (
    href: string,
    { proxy = "1", relay = "1" }: { proxy?: string; relay?: string } = {},
  ) => {
    vi.resetModules();
    vi.stubGlobal("window", { location: { href } });
    vi.stubEnv("NEXT_PUBLIC_RPC_URL", "https://fallback.test");
    vi.stubEnv("NEXT_PUBLIC_WS_URL", "wss://fallback.test");
    vi.stubEnv("NEXT_PUBLIC_RPC_PROXY", proxy);
    vi.stubEnv("NEXT_PUBLIC_RPC_RELAY", relay);
    const sockets: string[] = [];
    vi.doMock("@solana/kit", async (original) => ({
      ...(await original<typeof import("@solana/kit")>()),
      createSolanaRpcSubscriptions: (url: string) => {
        sockets.push(url);
        return {};
      },
    }));
    const rpc = await import("./rpc");
    rpc.createAppRuntime();
    return { sockets, verdictOf: rpc.subscriptionsRpcUrl() };
  };

  afterEach(() => {
    vi.doUnmock("@solana/kit");
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("opens the relay on the page's origin, gated on the keyed route", async () => {
    await expect(load("https://app.test/swap")).resolves.toEqual({
      sockets: ["wss://app.test/api/rpc/ws"],
      verdictOf: "https://app.test/api/rpc",
    });
    await expect(load("http://localhost:3000/swap")).resolves.toMatchObject({
      sockets: ["ws://localhost:3000/api/rpc/ws"],
    });
  });

  it.each([
    ["the relay is off", { relay: "" }],
    ["the keyed route is off", { proxy: "" }],
  ])("keeps the public socket when %s", async (_, flags) => {
    const { sockets, verdictOf } = await load("https://app.test/swap", flags);
    expect(sockets).toEqual(["wss://fallback.test"]);
    expect(new URL(verdictOf).hostname).toBe("fallback.test");
  });
});
