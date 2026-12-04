import { createClient } from "@solana/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  WARMUP_FAILED_MESSAGE,
  WARMUP_SKIPPED,
  withoutWarmupRead,
} from "./clientWarmup";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("client warm-up read", () => {
  it("is sent by a bare createClient", async () => {
    const fetchMock = vi.fn(async () => new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    createClient({
      endpoint: "https://rpc.test",
      logger: () => undefined,
    });
    await Promise.resolve();
    expect(fetchMock).toHaveBeenCalled();
  });

  it("never reaches the network inside withoutWarmupRead", async () => {
    const fetchMock = vi.fn(async () => new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    const logged: { message: string; data?: Record<string, unknown> }[] = [];
    withoutWarmupRead(() =>
      createClient({
        endpoint: "https://rpc.test",
        logger: (entry) => logged.push(entry),
      }),
    );
    // The real fetch is back as soon as the build returns.
    expect(globalThis.fetch).toBe(fetchMock);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(fetchMock).not.toHaveBeenCalled();
    const warmup = logged.find((e) => e.message === WARMUP_FAILED_MESSAGE);
    expect(warmup?.data?.message).toBe(WARMUP_SKIPPED);
  });
});
