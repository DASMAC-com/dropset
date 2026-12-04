import {
  type RpcTransport,
  SOLANA_ERROR__RPC__TRANSPORT_HTTP_ERROR,
  SolanaError,
} from "@solana/kit";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  appBackoffCapMs,
  breakerFor,
  classifyFailure,
  createBreaker,
  createBreakerTransport,
  markInFlight,
  pausedUntil,
  RpcPausedError,
  resetBreakers,
  retryAfterMs,
  setAppEndpoints,
  subscribeBreakers,
} from "./rpcBreaker";

const URL_A = "https://a.test";
const URL_B = "https://b.test";

const httpError = (statusCode: number, headers: Record<string, string> = {}) =>
  new SolanaError(SOLANA_ERROR__RPC__TRANSPORT_HTTP_ERROR, {
    headers: new Headers(headers),
    message: "",
    statusCode,
  });

// An endpoint answering each call by `respond`: a value is a 2xx body (a
// JSON-RPC error included), a thrown error a provider failure.
const endpoint = (respond: (method: string) => unknown) =>
  vi.fn(async ({ payload }: Parameters<RpcTransport>[0]) => {
    const result = respond((payload as { method: string }).method);
    if (result instanceof Error) throw result;
    return result;
  }) as unknown as RpcTransport & ReturnType<typeof vi.fn>;

const send = (transport: RpcTransport, method = "getAccountInfo") =>
  transport({ payload: { method } });

// A breaker on a hand-driven clock, waiting the curve's whole delay.
const harness = (respond: (method: string) => unknown) => {
  let clock = 0;
  const raw = endpoint(respond);
  const breaker = createBreaker(URL_A, {
    curve: { baseMs: 2_000, capMs: 60_000 },
    now: () => clock,
    random: () => 1,
  });
  return {
    raw,
    breaker,
    transport: createBreakerTransport(breaker, raw),
    advance: (ms: number) => {
      clock += ms;
    },
  };
};

describe("classifying a failure", () => {
  it("reads a 403 or 429 as blocked", () => {
    expect(classifyFailure(httpError(403))).toBe("blocked");
    expect(classifyFailure(httpError(429))).toBe("blocked");
  });

  it("reads a network error, a timeout or any 5xx as a network failure", () => {
    expect(classifyFailure(new TypeError("Failed to fetch"))).toBe("network");
    expect(classifyFailure(httpError(502))).toBe("network");
    expect(classifyFailure(httpError(503))).toBe("network");
    const timeout = new AbortController();
    timeout.abort(new DOMException("timed out", "TimeoutError"));
    expect(classifyFailure(new Error("aborted"), timeout.signal)).toBe(
      "network",
    );
  });

  it("reads a caller's abort and a request's own 4xx as saying nothing", () => {
    const abort = new AbortController();
    abort.abort();
    expect(classifyFailure(new Error("aborted"), abort.signal)).toBe("neutral");
    expect(classifyFailure(httpError(400))).toBe("neutral");
  });

  it("reads a Retry-After in seconds or as a date", () => {
    expect(retryAfterMs(httpError(429, { "retry-after": "30" }))).toBe(30_000);
    expect(
      retryAfterMs(
        httpError(429, { "retry-after": new Date(90_000).toUTCString() }),
        30_000,
      ),
    ).toBe(60_000);
    expect(retryAfterMs(httpError(429))).toBeUndefined();
    expect(retryAfterMs(new Error("x"))).toBeUndefined();
  });
});

describe("breaker", () => {
  it("opens on one 403, and sends nothing while open", async () => {
    const h = harness(() => httpError(403));
    await expect(send(h.transport)).rejects.toThrow();
    expect(h.breaker.state()).toBe("open");
    await expect(send(h.transport)).rejects.toBeInstanceOf(RpcPausedError);
    expect(h.raw).toHaveBeenCalledOnce();
  });

  it("opens on one 429", async () => {
    const h = harness(() => httpError(429));
    await expect(send(h.transport)).rejects.toThrow();
    expect(h.breaker.state()).toBe("open");
  });

  it("opens on the third consecutive network failure, not before", async () => {
    const h = harness(() => new TypeError("Failed to fetch"));
    await expect(send(h.transport)).rejects.toThrow();
    await expect(send(h.transport)).rejects.toThrow();
    expect(h.breaker.state()).toBe("closed");
    await expect(send(h.transport)).rejects.toThrow();
    expect(h.breaker.state()).toBe("open");
  });

  it("counts a success as breaking a run of network failures", async () => {
    let up = false;
    const h = harness(() => (up ? { result: 1 } : new TypeError("down")));
    await expect(send(h.transport)).rejects.toThrow();
    await expect(send(h.transport)).rejects.toThrow();
    up = true;
    await send(h.transport);
    up = false;
    await expect(send(h.transport)).rejects.toThrow();
    await expect(send(h.transport)).rejects.toThrow();
    expect(h.breaker.state()).toBe("closed");
  });

  it("does not open on a JSON-RPC error inside a 2xx", async () => {
    const h = harness(() => ({ error: { code: -32601, message: "disabled" } }));
    for (let i = 0; i < 5; i++) await send(h.transport);
    expect(h.breaker.state()).toBe("closed");
  });

  it("admits one trial once the window passes; success closes it", async () => {
    let up = false;
    const h = harness(() => (up ? { result: 1 } : httpError(429)));
    await expect(send(h.transport)).rejects.toThrow();
    h.advance(1_999);
    await expect(send(h.transport)).rejects.toBeInstanceOf(RpcPausedError);
    h.advance(1);
    up = true;
    await expect(send(h.transport)).resolves.toEqual({ result: 1 });
    expect(h.breaker.state()).toBe("closed");
    expect(h.breaker.retryAt()).toBeNull();
  });

  it("holds other calls while the trial is in flight", async () => {
    let release: (v: unknown) => void = () => {};
    let first = true;
    const raw = vi.fn(async () => {
      if (first) {
        first = false;
        throw httpError(429);
      }
      return new Promise((resolve) => {
        release = resolve;
      });
    }) as unknown as RpcTransport;
    let clock = 0;
    const breaker = createBreaker(URL_A, {
      now: () => clock,
      random: () => 1,
      curve: { baseMs: 2_000, capMs: 60_000 },
    });
    const t = createBreakerTransport(breaker, raw);
    await expect(send(t)).rejects.toThrow();
    clock = 2_000;
    const trial = send(t);
    expect(breaker.state()).toBe("trial");
    await expect(send(t)).rejects.toBeInstanceOf(RpcPausedError);
    release({ result: 1 });
    await trial;
    expect(breaker.state()).toBe("closed");
  });

  it("reopens a failed trial with the next window, and resets after", async () => {
    let up = false;
    const h = harness(() => (up ? { result: 1 } : httpError(429)));
    await expect(send(h.transport)).rejects.toThrow();
    expect(h.breaker.retryAt()).toBe(2_000);
    h.advance(2_000);
    await expect(send(h.transport)).rejects.toThrow();
    // The second window is twice the first.
    expect(h.breaker.retryAt()).toBe(2_000 + 4_000);
    h.advance(4_000);
    up = true;
    await send(h.transport);
    up = false;
    await expect(send(h.transport)).rejects.toThrow();
    // Closed in between, so the curve starts over.
    expect(h.breaker.retryAt()).toBe(6_000 + 2_000);
  });

  it("holds the window to a provider's Retry-After", async () => {
    const h = harness(() => httpError(429, { "retry-after": "30" }));
    await expect(send(h.transport)).rejects.toThrow();
    expect(h.breaker.retryAt()).toBe(30_000);
  });

  it("hands the trial on when the caller aborts it", async () => {
    const h = harness(() => httpError(429));
    await expect(send(h.transport)).rejects.toThrow();
    h.advance(2_000);
    const abort = new AbortController();
    abort.abort();
    await expect(
      h.transport({ payload: { method: "getSlot" }, signal: abort.signal }),
    ).rejects.toThrow();
    expect(h.breaker.state()).toBe("open");
    // The window has passed, so the very next call is the trial.
    await expect(send(h.transport)).rejects.not.toBeInstanceOf(RpcPausedError);
  });

  it("moves out of trial only on the trial's own outcome", () => {
    let clock = 0;
    const breaker = createBreaker(URL_A, {
      curve: { baseMs: 2_000, capMs: 60_000 },
      now: () => clock,
      random: () => 1,
    });
    breaker.record("blocked");
    clock = 2_000;
    const trial = breaker.admit(false);
    expect(breaker.state()).toBe("trial");
    // An exempt call aborted, and another failed, while the trial is out.
    const exempt = breaker.admit(true);
    breaker.record("neutral", undefined, exempt ?? undefined);
    breaker.record("network", undefined, exempt ?? undefined);
    expect(breaker.state()).toBe("trial");
    expect(breaker.admit(false)).toBeNull();
    // The trial's own failure reopens it with the next window.
    breaker.record("blocked", undefined, trial ?? undefined);
    expect(breaker.state()).toBe("open");
    expect(breaker.retryAt()).toBe(2_000 + 4_000);
  });

  it("reopens a trial that never settles once it outlives its timeout", () => {
    let clock = 0;
    const breaker = createBreaker(URL_A, {
      curve: { baseMs: 2_000, capMs: 60_000 },
      trialTimeoutMs: 10_000,
      now: () => clock,
      random: () => 1,
    });
    breaker.record("blocked");
    clock = 2_000;
    const trial = breaker.admit(false);
    clock = 11_999;
    expect(breaker.admit(false)).toBeNull();
    expect(breaker.state()).toBe("trial");
    clock = 12_000;
    expect(breaker.admit(false)).toBeNull();
    expect(breaker.state()).toBe("open");
    expect(breaker.retryAt()).toBe(12_000 + 4_000);
    // The hung call settling late is no longer the trial.
    breaker.record("network", undefined, trial ?? undefined);
    expect(breaker.retryAt()).toBe(16_000);
  });

  it("clamps a provider's Retry-After", () => {
    expect(retryAfterMs(httpError(429, { "retry-after": "99999999" }))).toBe(
      300_000,
    );
  });

  it("always sends the exempt methods, and they still feed the count", async () => {
    let up = false;
    const h = harness(() => (up ? { result: 1 } : httpError(429)));
    await expect(send(h.transport)).rejects.toThrow();
    for (const method of [
      "sendTransaction",
      "getLatestBlockhash",
      "getEpochInfo",
      "getSignatureStatuses",
    ])
      await expect(send(h.transport, method)).rejects.not.toBeInstanceOf(
        RpcPausedError,
      );
    expect(h.raw).toHaveBeenCalledTimes(5);
    up = true;
    await send(h.transport, "getSignatureStatuses");
    expect(h.breaker.state()).toBe("closed");
  });

  it("pauses the tape's getTransaction but sends an in-flight one", async () => {
    const h = harness(() => httpError(429));
    await expect(send(h.transport)).rejects.toThrow();
    await expect(send(h.transport, "getTransaction")).rejects.toBeInstanceOf(
      RpcPausedError,
    );
    await expect(
      send(markInFlight(h.transport), "getTransaction"),
    ).rejects.not.toBeInstanceOf(RpcPausedError);
    expect(h.raw).toHaveBeenCalledTimes(2);
  });
});

describe("the page's breakers", () => {
  afterEach(() => resetBreakers());

  it("keeps one breaker per endpoint URL", () => {
    expect(breakerFor(URL_A)).toBe(breakerFor(URL_A));
    expect(breakerFor(URL_A)).not.toBe(breakerFor(URL_B));
  });

  it("reads paused only while every app endpoint is open", () => {
    setAppEndpoints([URL_A, URL_B]);
    const listener = vi.fn();
    const unsubscribe = subscribeBreakers(listener);
    expect(pausedUntil()).toBeNull();
    breakerFor(URL_A).record("blocked");
    expect(pausedUntil()).toBeNull();
    breakerFor(URL_B).record("blocked");
    expect(pausedUntil()).toEqual(expect.any(Number));
    breakerFor(URL_A).admit(false);
    breakerFor(URL_B).record("success");
    expect(pausedUntil()).toBeNull();
    expect(listener).toHaveBeenCalled();
    unsubscribe();
  });

  it("caps the app's curve low only when every endpoint is loopback", () => {
    expect(appBackoffCapMs()).toBe(60_000);
    setAppEndpoints(["http://127.0.0.1:8899"]);
    expect(appBackoffCapMs()).toBe(4_000);
    setAppEndpoints(["http://127.0.0.1:8899", URL_A]);
    expect(appBackoffCapMs()).toBe(60_000);
  });
});
