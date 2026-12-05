import { address } from "@solana/kit";
import { beforeEach, describe, expect, it, vi } from "vitest";

const resolveEclobRoute = vi.fn();
vi.mock("./route", () => ({
  resolveEclobRoute: (...args: unknown[]) => resolveEclobRoute(...args),
}));

const { cachedPairMarket, resetPairMarkets, resolvePairMarket } = await import(
  "./pairMarket"
);

const A = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v";
const B = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB";
const rpc = {} as Parameters<typeof resolvePairMarket>[0];

// The market for (A, B) sits in the second orientation: base B, quote A.
const routeFor = (from: string) => ({
  programAddress: address("11111111111111111111111111111112"),
  market: address("11111111111111111111111111111113"),
  baseMint: address(B),
  quoteMint: address(A),
  baseTokenProgram: address("11111111111111111111111111111114"),
  quoteTokenProgram: address("11111111111111111111111111111114"),
  side: from === A ? "buy" : "sell",
});

beforeEach(() => {
  resetPairMarkets();
  resolveEclobRoute.mockReset();
});

describe("pair market cache", () => {
  it("resolves once per unordered pair, whatever the direction", async () => {
    resolveEclobRoute.mockImplementation(async (_rpc, from: string) =>
      routeFor(from),
    );
    const first = await resolvePairMarket(rpc, A, B);
    const flipped = await resolvePairMarket(rpc, B, A);
    expect(resolveEclobRoute).toHaveBeenCalledTimes(1);
    expect(flipped).toBe(first);
    expect(first?.baseDisplayMint).toBe(B);
    expect(cachedPairMarket(B, A)).toBe(first);
  });

  it("shares one lookup between concurrent callers", async () => {
    resolveEclobRoute.mockImplementation(async (_rpc, from: string) =>
      routeFor(from),
    );
    await Promise.all([
      resolvePairMarket(rpc, A, B),
      resolvePairMarket(rpc, B, A),
    ]);
    expect(resolveEclobRoute).toHaveBeenCalledTimes(1);
  });

  it("caches a miss on a deployed cluster", async () => {
    resolveEclobRoute.mockResolvedValue(null);
    expect(await resolvePairMarket(rpc, A, B)).toBeNull();
    expect(await resolvePairMarket(rpc, B, A)).toBeNull();
    expect(resolveEclobRoute).toHaveBeenCalledTimes(1);
  });

  it("does not cache a failed lookup", async () => {
    resolveEclobRoute.mockRejectedValueOnce(new Error("down"));
    await expect(resolvePairMarket(rpc, A, B)).rejects.toThrow("down");
    expect(cachedPairMarket(A, B)).toBeUndefined();
  });
});
