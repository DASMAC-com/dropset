import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ALL_STABLECOIN_MINTS } from "../data/currencies";

// One mint per getMultipleAccounts chunk, so each mint's fate is its chunk's.
vi.mock("../env", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../env")>()),
  GET_MULTIPLE_ACCOUNTS_BATCH_SIZE: 1,
}));
// The ATA derivation hashes on WebCrypto, which settles on real I/O that fake
// timers cannot flush; the mint stands in for its ATA.
vi.mock("@solana-program/token", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@solana-program/token")>()),
  findAssociatedTokenPda: async ({ mint }: { mint: string }) => [mint],
}));

type Rpc = Parameters<
  typeof import("./useAllBalances")["balancesForTest"]["request"]
>[0];

const OWNER = "11111111111111111111111111111111";
const [MINT_A = "", MINT_B = ""] = ALL_STABLECOIN_MINTS;

// The module caches at module scope, so each case imports a fresh copy.
const load = async () => {
  vi.resetModules();
  return (await import("./useAllBalances")).balancesForTest;
};

// An RPC whose getMultipleAccounts answers from `answer`, called once per
// chunk with the call's index; every account comes back absent (no ATA).
const fakeRpc = (answer: (call: number) => "ok" | "fail") => {
  let calls = 0;
  const getMultipleAccounts = vi.fn((atas: readonly string[]) => ({
    send: async () => {
      if (answer(calls++) === "fail") throw new Error("429 Too Many Requests");
      return { value: atas.map(() => null) };
    },
  }));
  // A structural stand-in: only getMultipleAccounts is ever called.
  const rpc = { getMultipleAccounts } as unknown as Rpc;
  return { rpc, getMultipleAccounts };
};

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("balance fetches", () => {
  it("fails only the mints of a failed chunk", async () => {
    const m = await load();
    // The chunks go out in mint order: A's fails, B's answers.
    const { rpc } = fakeRpc((call) => (call === 0 ? "fail" : "ok"));
    m.subscribe(() => undefined);
    m.request(rpc, OWNER, [MINT_A, MINT_B]);
    await vi.advanceTimersByTimeAsync(0);

    expect(m.state(MINT_A)).toMatchObject({ fetched: false });
    expect(m.state(MINT_A).error).toMatch(/429/);
    expect(m.state(MINT_B)).toEqual({
      balance: null,
      fetched: true,
      error: null,
    });
  });

  it("retries a failed mint on the backoff until it recovers", async () => {
    const m = await load();
    // Two failures, then the endpoint answers.
    const { rpc, getMultipleAccounts } = fakeRpc((call) =>
      call < 2 ? "fail" : "ok",
    );
    m.subscribe(() => undefined);
    m.request(rpc, OWNER, [MINT_A]);
    await vi.advanceTimersByTimeAsync(0);
    expect(getMultipleAccounts).toHaveBeenCalledTimes(1);

    // The first retry waits between 1 and 2 s (half to all of the 2 s base).
    await vi.advanceTimersByTimeAsync(999);
    expect(getMultipleAccounts).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1_001);
    expect(getMultipleAccounts).toHaveBeenCalledTimes(2);
    expect(m.state(MINT_A).error).not.toBeNull();

    // The second waits between 2 and 4 s, and recovers the mint.
    await vi.advanceTimersByTimeAsync(4_000);
    expect(getMultipleAccounts).toHaveBeenCalledTimes(3);
    expect(m.state(MINT_A)).toEqual({
      balance: null,
      fetched: true,
      error: null,
    });

    // Recovered: nothing further is sent.
    await vi.advanceTimersByTimeAsync(120_000);
    expect(getMultipleAccounts).toHaveBeenCalledTimes(3);
  });

  it("retries every failed mint in one request", async () => {
    const m = await load();
    const { rpc, getMultipleAccounts } = fakeRpc((call) =>
      call < 2 ? "fail" : "ok",
    );
    m.subscribe(() => undefined);
    m.request(rpc, OWNER, [MINT_A, MINT_B]);
    await vi.advanceTimersByTimeAsync(2_000);
    // Both chunks failed; one retry flush re-sends both, one chunk each.
    expect(getMultipleAccounts).toHaveBeenCalledTimes(4);
    expect(m.state(MINT_A).fetched).toBe(true);
    expect(m.state(MINT_B).fetched).toBe(true);
  });

  it("does not retry while no consumer is mounted", async () => {
    const m = await load();
    const { rpc, getMultipleAccounts } = fakeRpc(() => "fail");
    m.request(rpc, OWNER, [MINT_A]);
    await vi.advanceTimersByTimeAsync(120_000);
    expect(getMultipleAccounts).toHaveBeenCalledTimes(1);
  });
});
