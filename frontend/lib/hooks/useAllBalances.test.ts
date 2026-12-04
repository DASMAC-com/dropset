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

type Answer = "ok" | "fail" | "null";

// An RPC whose getMultipleAccounts answers from `answer`, called once per
// chunk with the call's index: "ok" returns every account absent (no ATA),
// "fail" rejects, "null" resolves a malformed `{ value: null }`. `delayMs`
// holds a call's answer back. `at` records each call's (fake) send time.
const fakeRpc = (
  answer: (call: number) => Answer,
  delayMs: (call: number) => number = () => 0,
) => {
  let calls = 0;
  const at: number[] = [];
  const getMultipleAccounts = vi.fn((atas: readonly string[]) => ({
    send: async () => {
      const call = calls++;
      at.push(Date.now());
      const wait = delayMs(call);
      if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
      const kind = answer(call);
      if (kind === "fail") throw new Error("429 Too Many Requests");
      if (kind === "null") return { value: null };
      return { value: atas.map(() => null) };
    },
  }));
  // A structural stand-in: only getMultipleAccounts is ever called.
  const rpc = { getMultipleAccounts } as unknown as Rpc;
  return { rpc, getMultipleAccounts, at };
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
    const { rpc, getMultipleAccounts, at } = fakeRpc((call) =>
      call < 2 ? "fail" : "ok",
    );
    m.subscribe(() => undefined);
    m.request(rpc, OWNER, [MINT_A, MINT_B]);
    await vi.advanceTimersByTimeAsync(2_000);
    // Both chunks failed; one retry flush re-sends both, one chunk each, at
    // the same instant — per-mint timers would draw two different waits.
    expect(getMultipleAccounts).toHaveBeenCalledTimes(4);
    expect(at[2]).toBe(at[3]);
    expect(m.state(MINT_A).fetched).toBe(true);
    expect(m.state(MINT_B).fetched).toBe(true);
  });

  it("fails a chunk whose answer is malformed, and retries it", async () => {
    const m = await load();
    const { rpc, getMultipleAccounts } = fakeRpc((call) =>
      call === 0 ? "null" : "ok",
    );
    m.subscribe(() => undefined);
    m.request(rpc, OWNER, [MINT_A, MINT_B]);
    await vi.advanceTimersByTimeAsync(0);
    expect(m.state(MINT_A).error).toMatch(/out of alignment/);
    expect(m.state(MINT_B).fetched).toBe(true);
    await vi.advanceTimersByTimeAsync(2_000);
    expect(getMultipleAccounts).toHaveBeenCalledTimes(3);
    expect(m.state(MINT_A)).toEqual({
      balance: null,
      fetched: true,
      error: null,
    });
  });

  it("starts the curve over after a recovery", async () => {
    // Every wait lands at three quarters of its delay.
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    const m = await load();
    // Fail, fail, recover; then a later fetch fails again.
    const { rpc, at } = fakeRpc((call) =>
      call < 2 || call === 3 ? "fail" : "ok",
    );
    m.subscribe(() => undefined);
    m.request(rpc, OWNER, [MINT_A]);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(at).toHaveLength(3);
    // A forced refetch fails: the next retry is back on the first step,
    // 1.5 s out, not the third step's 6 s.
    m.request(rpc, OWNER, [MINT_A], true);
    await vi.advanceTimersByTimeAsync(0);
    const failedAt = Date.now();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(at).toHaveLength(5);
    expect((at[4] ?? 0) - failedAt).toBe(1_500);
  });

  it("does not climb the curve for a mint still in flight", async () => {
    // Every wait lands at three quarters of its delay.
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    const m = await load();
    // A fails at once; its first retry (call 1) hangs 3 s and fails; B's
    // request (call 2) lands meanwhile; A's second retry (call 3) recovers.
    const { rpc, at } = fakeRpc(
      (call) => (call <= 1 ? "fail" : "ok"),
      (call) => (call === 1 ? 3_000 : 0),
    );
    m.subscribe(() => undefined);
    m.request(rpc, OWNER, [MINT_A]);
    await vi.advanceTimersByTimeAsync(2_000);
    expect(at).toHaveLength(2);
    const retriedAt = at[1] ?? 0;
    m.request(rpc, OWNER, [MINT_B]);
    await vi.advanceTimersByTimeAsync(10_000);
    // A's second retry waits the curve's second step (3 s here) from its
    // first retry failing 3 s after it was sent, not on a timer B's success
    // armed early.
    expect((at[3] ?? 0) - retriedAt).toBe(6_000);
    expect(m.state(MINT_A).fetched).toBe(true);
  });

  it("does not retry while no consumer is mounted", async () => {
    const m = await load();
    const { rpc, getMultipleAccounts } = fakeRpc(() => "fail");
    m.request(rpc, OWNER, [MINT_A]);
    await vi.advanceTimersByTimeAsync(120_000);
    expect(getMultipleAccounts).toHaveBeenCalledTimes(1);
  });
});
