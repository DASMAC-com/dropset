import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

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

const SPACING = 500;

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
    const queue = createFillReadQueue(read, SPACING);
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
    const queue = createFillReadQueue(read, SPACING);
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

  it("drops a duplicate already held, and stops cleanly", async () => {
    const slow = vi.fn(
      () => new Promise<void>((resolve) => setTimeout(resolve, 5_000)),
    );
    const queue = createFillReadQueue(slow, SPACING);
    queue.push("a");
    queue.push("b");
    queue.push("b");
    queue.stop();
    expect(doc.listenerCount()).toBe(0);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(slow).toHaveBeenCalledTimes(1);
    expect(slow).toHaveBeenCalledWith("a");
  });
});
