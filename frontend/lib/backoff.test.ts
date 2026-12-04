import { describe, expect, it } from "vitest";

import {
  backoffCapMs,
  backoffDelayMs,
  backoffWaitMs,
  createBackoff,
} from "./backoff";
import { BACKOFF_LOOPBACK_CAP_MS, BACKOFF_REMOTE_CAP_MS } from "./data/timings";

const CURVE = { baseMs: 2_000, capMs: 60_000 };

describe("backoff curve", () => {
  it("doubles from the base on each consecutive failure", () => {
    expect([1, 2, 3, 4, 5].map((n) => backoffDelayMs(n, CURVE))).toEqual([
      2_000, 4_000, 8_000, 16_000, 32_000,
    ]);
  });

  it("stops at the cap", () => {
    expect(backoffDelayMs(6, CURVE)).toBe(60_000);
    expect(backoffDelayMs(40, CURVE)).toBe(60_000);
  });

  it("never pulls a delay below the base", () => {
    expect(backoffDelayMs(1, { baseMs: 15_000, capMs: 4_000 })).toBe(15_000);
  });

  it("draws the wait between half the delay and the whole delay", () => {
    expect(backoffWaitMs(3, CURVE, () => 0)).toBe(4_000);
    expect(backoffWaitMs(3, CURVE, () => 0.5)).toBe(6_000);
    expect(backoffWaitMs(3, CURVE, () => 1)).toBe(8_000);
  });

  it("caps a loopback endpoint low and a remote one at a minute", () => {
    expect(backoffCapMs("http://127.0.0.1:8899")).toBe(BACKOFF_LOOPBACK_CAP_MS);
    expect(backoffCapMs("http://localhost:8899")).toBe(BACKOFF_LOOPBACK_CAP_MS);
    expect(backoffCapMs("https://solana-rpc.publicnode.com")).toBe(
      BACKOFF_REMOTE_CAP_MS,
    );
    expect(BACKOFF_LOOPBACK_CAP_MS).toBe(4_000);
    expect(BACKOFF_REMOTE_CAP_MS).toBe(60_000);
  });

  it("counts failures, honours a floor, and starts over on reset", () => {
    const backoff = createBackoff(CURVE, () => 1);
    expect(backoff.fail()).toBe(2_000);
    expect(backoff.fail()).toBe(4_000);
    expect(backoff.fail(30_000)).toBe(30_000);
    expect(backoff.failures()).toBe(3);
    backoff.reset();
    expect(backoff.fail()).toBe(2_000);
  });
});
