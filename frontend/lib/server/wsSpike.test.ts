import { afterEach, describe, expect, it, vi } from "vitest";
import type { RelaySocket } from "./rpcRelay";
import { echoOnce, wsSpike } from "./wsSpike";

const SITE = "https://dropset.test";
const env = { RPC_PROVIDER_ORIGIN: `${SITE}/` };

const request = (origin: string | null, method = "GET") =>
  new Request("https://dropset.test/api/rpc/ws-spike", {
    method,
    headers: origin === null ? {} : { origin },
  });

const upgraded = () => Promise.resolve(new Response(null, { status: 204 }));

// A stand-in socket recording what the spike sends and how it closes.
const fakeSocket = () => {
  const listeners: Record<string, ((...args: unknown[]) => void)[]> = {};
  const sent: string[] = [];
  const closes: [number | undefined, string | undefined][] = [];
  const socket = {
    readyState: 1,
    send: (data: string) => sent.push(data),
    close: (code?: number, reason?: string) => closes.push([code, reason]),
    on: (event: string, listener: (...args: unknown[]) => void) => {
      listeners[event] = [...(listeners[event] ?? []), listener];
    },
  } as unknown as RelaySocket;
  const emit = (event: string, ...args: unknown[]) => {
    for (const listener of listeners[event] ?? []) listener(...args);
  };
  return { socket, sent, closes, emit };
};

afterEach(() => vi.useRealTimers());

describe("wsSpike", () => {
  it("refuses without the site's origin configured, naming the variable", async () => {
    const res = await wsSpike(request(SITE), { env: {}, upgrade: upgraded });
    expect(res.status).toBe(500);
    expect((await res.json()).msg).toMatch(/RPC_PROVIDER_ORIGIN/);
  });

  it("refuses a method other than GET", async () => {
    const res = await wsSpike(request(SITE, "POST"), {
      env,
      upgrade: upgraded,
    });
    expect(res.status).toBe(405);
    expect(res.headers.get("allow")).toBe("GET");
  });

  it("refuses a foreign or missing Origin before upgrading", async () => {
    const upgrade = vi.fn(upgraded);
    for (const origin of ["https://evil.test", null]) {
      const res = await wsSpike(request(origin), { env, upgrade });
      expect(res.status).toBe(403);
    }
    expect(upgrade).not.toHaveBeenCalled();
  });

  it("upgrades the site's own origin, and answers 503 where it cannot", async () => {
    const ok = await wsSpike(request(SITE), { env, upgrade: upgraded });
    expect(ok.status).toBe(204);
    const off = await wsSpike(request(SITE), {
      env,
      upgrade: () => Promise.reject(new Error("not available")),
    });
    expect(off.status).toBe(503);
  });
});

describe("echoOnce", () => {
  it("echoes the first message once, then closes normally", () => {
    const { socket, sent, closes, emit } = fakeSocket();
    echoOnce(socket, 10_000);
    emit("message", Buffer.from("hello"), false);
    emit("message", Buffer.from("again"), false);
    expect(sent).toEqual(["hello"]);
    expect(closes).toEqual([[1000, "Echoed"]]);
  });

  it("closes at the lifetime when nothing arrives", () => {
    vi.useFakeTimers();
    const { socket, closes } = fakeSocket();
    echoOnce(socket, 10_000);
    vi.advanceTimersByTime(9_999);
    expect(closes).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(closes).toEqual([[1000, "Spike lifetime reached"]]);
  });
});
