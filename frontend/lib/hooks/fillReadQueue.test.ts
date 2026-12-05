import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RECENT_FILLS_READ_SPACING_MS } from "../data/timings";
import { createFillReadQueue } from "./fillReadQueue";

// A `document` with just the surface the queue touches, so the visibility
// transitions can be driven by hand.
const fakeDocument = () => {
  const listeners = new Set<() => void>();
  const doc = {
    visibilityState: "visible" as "visible" | "hidden",
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
    listenerCount: () => listeners.size,
    setVisibility: (state: "visible" | "hidden") => {
      doc.visibilityState = state;
      for (const fn of listeners) fn();
    },
  };
  return doc;
};

// The shipped spacing, so a retune keeps the "two a second" cases honest.
const SPACING = RECENT_FILLS_READ_SPACING_MS;

describe("fill read queue", () => {
  let doc: ReturnType<typeof fakeDocument>;
  let reads: string[];
  const read = async (item: string) => {
    reads.push(item);
  };

  beforeEach(() => {
    vi.useFakeTimers();
    doc = fakeDocument();
    vi.stubGlobal("document", doc);
    reads = [];
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("reads at most two a second, keeping the newest of a burst", async () => {
    const queue = createFillReadQueue(read, { spacingMs: SPACING });
    for (let i = 0; i < 10; i++) queue.push(`sig${i}`);
    await vi.advanceTimersByTimeAsync(0);
    // The first starts at once; the burst behind it keeps only its newest two.
    expect(reads).toEqual(["sig0"]);

    await vi.advanceTimersByTimeAsync(1_000);
    expect(reads).toEqual(["sig0", "sig8", "sig9"]);

    // A steady flood of one every 100 ms is still read two a second.
    reads = [];
    for (let t = 0; t < 30; t++) {
      queue.push(`flood${t}`);
      await vi.advanceTimersByTimeAsync(100);
    }
    expect(reads.length).toBeGreaterThanOrEqual(5);
    expect(reads.length).toBeLessThanOrEqual(7);
    queue.stop();
  });

  it("sends nothing while hidden and reads the newest when shown", async () => {
    const queue = createFillReadQueue(read, { spacingMs: SPACING });
    doc.setVisibility("hidden");
    for (let i = 0; i < 5; i++) {
      queue.push(`sig${i}`);
      await vi.advanceTimersByTimeAsync(2_000);
    }
    expect(reads).toEqual([]);

    doc.setVisibility("visible");
    await vi.advanceTimersByTimeAsync(1_000);
    expect(reads).toEqual(["sig3", "sig4"]);
    queue.stop();
  });

  it("drops a duplicate already held", async () => {
    const queue = createFillReadQueue(read, { spacingMs: SPACING });
    queue.push("a");
    queue.push("b");
    // Without the check, a second "b" while one is held would be read twice.
    queue.push("b");
    await vi.advanceTimersByTimeAsync(5_000);
    expect(reads).toEqual(["a", "b"]);
    queue.stop();
  });

  it("stops cleanly, reading nothing it held", async () => {
    const slow = vi.fn(
      () => new Promise<void>((resolve) => setTimeout(resolve, 5_000)),
    );
    const queue = createFillReadQueue(slow, { spacingMs: SPACING });
    queue.push("a");
    queue.push("b");
    queue.stop();
    expect(doc.listenerCount()).toBe(0);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(slow).toHaveBeenCalledTimes(1);
    expect(slow).toHaveBeenCalledWith("a", expect.any(AbortSignal));
  });

  it("keeps reading after a read that throws before returning", async () => {
    let first = true;
    const queue = createFillReadQueue(
      (item: string) => {
        if (first) {
          first = false;
          throw new Error("sync failure");
        }
        return read(item);
      },
      { spacingMs: SPACING },
    );
    queue.push("a");
    queue.push("b");
    await vi.advanceTimersByTimeAsync(1_000);
    expect(reads).toEqual(["b"]);
    queue.stop();
  });

  it("abandons a read that never settles after the timeout", async () => {
    const TIMEOUT = 10_000;
    let hungSignal: AbortSignal | undefined;
    // The first read ignores its signal and never settles: only the queue's
    // own deadline can free it.
    const queue = createFillReadQueue(
      (item: string, signal: AbortSignal) => {
        if (item === "hung") {
          hungSignal = signal;
          return new Promise<void>(() => {});
        }
        return read(item);
      },
      { spacingMs: SPACING, timeoutMs: TIMEOUT },
    );
    queue.push("hung");
    queue.push("next");
    await vi.advanceTimersByTimeAsync(TIMEOUT - 1);
    expect(reads).toEqual([]);
    expect(hungSignal?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    // The breaker classifies the read by this reason's name: a timeout is a
    // network failure.
    expect((hungSignal?.reason as DOMException).name).toBe("TimeoutError");
    expect(reads).toEqual(["next"]);
    queue.stop();
  });

  it("passes the owner's abort to the read in flight and reads no more", async () => {
    const owner = new AbortController();
    let inFlight: AbortSignal | undefined;
    const queue = createFillReadQueue(
      (item: string, signal: AbortSignal) => {
        inFlight = signal;
        reads.push(item);
        return new Promise<void>(() => {});
      },
      { spacingMs: SPACING, signal: owner.signal },
    );
    queue.push("a");
    queue.push("b");
    await vi.advanceTimersByTimeAsync(0);
    owner.abort();
    expect(inFlight?.aborted).toBe(true);
    expect((inFlight?.reason as DOMException).name).toBe("AbortError");
    await vi.advanceTimersByTimeAsync(20_000);
    expect(reads).toEqual(["a"]);
    queue.stop();
  });
});
