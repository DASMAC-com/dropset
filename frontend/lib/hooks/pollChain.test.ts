import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { type PollNext, startPollChain } from "./pollChain";

// A `document` with just the surface the chain touches, so the visibility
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

const INTERVAL = 1_000;

describe("poll chain", () => {
  let doc: ReturnType<typeof fakeDocument>;

  beforeEach(() => {
    vi.useFakeTimers();
    doc = fakeDocument();
    vi.stubGlobal("document", doc);
    vi.stubGlobal("window", globalThis);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  const start = (fire: (isLive: () => boolean) => Promise<PollNext>) =>
    startPollChain({ intervalMs: INTERVAL, initialDelayMs: 50, fire });

  it("waits out the initial delay, then ticks on the interval", async () => {
    const fire = vi.fn(async (): Promise<PollNext> => "again");
    start(fire);

    await vi.advanceTimersByTimeAsync(49);
    expect(fire).toHaveBeenCalledTimes(0);
    await vi.advanceTimersByTimeAsync(1);
    expect(fire).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(INTERVAL);
    expect(fire).toHaveBeenCalledTimes(2);
  });

  it("ends on stop and honours a tick's own delay", async () => {
    const answers: PollNext[] = [5_000, "stop"];
    const fire = vi.fn(async () => answers.shift() ?? "again");
    start(fire);

    await vi.advanceTimersByTimeAsync(50);
    expect(fire).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(INTERVAL);
    expect(fire).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5_000 - INTERVAL);
    expect(fire).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(10 * INTERVAL);
    expect(fire).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("pauses while hidden and ticks at once when shown", async () => {
    const fire = vi.fn(async (): Promise<PollNext> => "again");
    doc.visibilityState = "hidden";
    start(fire);

    await vi.advanceTimersByTimeAsync(10 * INTERVAL);
    expect(fire).toHaveBeenCalledTimes(0);
    // Still alive, waiting to resume.
    expect(vi.getTimerCount()).toBe(1);

    doc.setVisibility("visible");
    await vi.advanceTimersByTimeAsync(0);
    expect(fire).toHaveBeenCalledTimes(1);
  });

  // The regression the generation id exists for: a refocus while a tick is
  // awaiting must not leave the stale tick's reschedule running beside the
  // fresh chain, doubling the cadence.
  it("keeps one chain live across a refocus mid-tick", async () => {
    let release: (() => void) | undefined;
    const seenLive: boolean[] = [];
    const fire = vi.fn(async (isLive: () => boolean): Promise<PollNext> => {
      if (fire.mock.calls.length === 1) {
        await new Promise<void>((r) => {
          release = r;
        });
        seenLive.push(isLive());
      }
      return "again";
    });
    start(fire);

    await vi.advanceTimersByTimeAsync(50);
    expect(fire).toHaveBeenCalledTimes(1);
    doc.setVisibility("visible");
    await vi.advanceTimersByTimeAsync(0);
    expect(fire).toHaveBeenCalledTimes(2);

    release?.();
    await vi.advanceTimersByTimeAsync(0);
    expect(seenLive).toEqual([false]);
    expect(vi.getTimerCount()).toBe(1);

    await vi.advanceTimersByTimeAsync(INTERVAL);
    expect(fire).toHaveBeenCalledTimes(3);
  });

  // What every hook's state guard leans on: a tick still awaiting when its
  // effect is torn down must read as dead, or it writes into the next one.
  it("marks an in-flight tick dead once stopped", async () => {
    let release: (() => void) | undefined;
    const seenLive: boolean[] = [];
    const fire = vi.fn(async (isLive: () => boolean): Promise<PollNext> => {
      await new Promise<void>((r) => {
        release = r;
      });
      seenLive.push(isLive());
      return "again";
    });
    const chain = start(fire);

    await vi.advanceTimersByTimeAsync(50);
    chain.stop();
    release?.();
    await vi.advanceTimersByTimeAsync(10 * INTERVAL);
    expect(seenLive).toEqual([false]);
    expect(fire).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("pauses a running chain when the tab is hidden", async () => {
    const fire = vi.fn(async (): Promise<PollNext> => "again");
    start(fire);

    await vi.advanceTimersByTimeAsync(50);
    expect(fire).toHaveBeenCalledTimes(1);
    doc.setVisibility("hidden");
    await vi.advanceTimersByTimeAsync(10 * INTERVAL);
    expect(fire).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(1);
  });

  it("goes quiet on stop, and a later restart is a no-op", async () => {
    const fire = vi.fn(async (): Promise<PollNext> => "again");
    const chain = start(fire);

    await vi.advanceTimersByTimeAsync(50);
    chain.stop();
    expect(doc.listenerCount()).toBe(0);
    chain.restart();
    await vi.advanceTimersByTimeAsync(10 * INTERVAL);
    expect(fire).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  describe("on failure", () => {
    // A chain whose waits are the curve's whole delay (`random` → 1), capped
    // at 4 intervals, with the recovery signal in the test's hand.
    const startFailing = (fire: () => Promise<PollNext>) => {
      const recovered = new Set<() => void>();
      const chain = startPollChain({
        intervalMs: INTERVAL,
        initialDelayMs: 0,
        fire,
        capMs: () => 4 * INTERVAL,
        random: () => 1,
        onRecovered: (fn) => {
          recovered.add(fn);
          return () => recovered.delete(fn);
        },
      });
      const recover = () => {
        for (const fn of recovered) fn();
      };
      return { chain, recover, listeners: () => recovered.size };
    };
    // When each call to the `timed` fire landed, relative to the start.
    let times: number[] = [];
    const callTimes = (t0: number) => times.map((t) => t - t0);
    const timed = (answer: () => PollNext) => {
      times = [];
      return vi.fn(async (): Promise<PollNext> => {
        times.push(Date.now());
        return answer();
      });
    };

    it("backs off on the curve to its cap, and again resets it", async () => {
      const answers: PollNext[] = [
        "failed",
        "failed",
        "failed",
        "failed",
        "again",
        "failed",
      ];
      const fire = timed(() => answers.shift() ?? "again");
      const t0 = Date.now();
      startFailing(fire);
      await vi.advanceTimersByTimeAsync(20 * INTERVAL);
      // Waits of 1, 2, 4 and 4 (the cap) intervals, then the interval after
      // a success, then the curve starts over at 1.
      expect(callTimes(t0).slice(0, 7)).toEqual([
        0, 1_000, 3_000, 7_000, 11_000, 12_000, 13_000,
      ]);
    });

    it("draws each wait between half the delay and the whole delay", async () => {
      const fire = timed(() => "failed");
      const t0 = Date.now();
      startPollChain({
        intervalMs: INTERVAL,
        initialDelayMs: 0,
        fire,
        capMs: () => 60 * INTERVAL,
        random: () => 0,
        onRecovered: () => () => {},
      });
      await vi.advanceTimersByTimeAsync(4 * INTERVAL);
      expect(callTimes(t0).slice(0, 3)).toEqual([0, 500, 1_500]);
    });

    it("restarts a failed chain within the jitter once an endpoint recovers", async () => {
      const answers: PollNext[] = ["failed", "failed", "failed"];
      const fire = timed(() => answers.shift() ?? "again");
      const { recover } = startFailing(fire);
      // Three failures in, the next wait is the 4-interval cap.
      await vi.advanceTimersByTimeAsync(3 * INTERVAL);
      expect(fire).toHaveBeenCalledTimes(3);
      recover();
      // `random` → 1 puts the restart at the jitter's far end, 2 s, well
      // before the 4 s backoff wait would have ended.
      await vi.advanceTimersByTimeAsync(1_999);
      expect(fire).toHaveBeenCalledTimes(3);
      await vi.advanceTimersByTimeAsync(2);
      expect(fire).toHaveBeenCalledTimes(4);
    });

    it("leaves a healthy chain on its interval when an endpoint recovers", async () => {
      const fire = timed(() => "again");
      const { recover } = startFailing(fire);
      await vi.advanceTimersByTimeAsync(0);
      recover();
      await vi.advanceTimersByTimeAsync(INTERVAL - 1);
      expect(fire).toHaveBeenCalledTimes(1);
    });

    it("does not restart a chain that asked to stop after a failure", async () => {
      const answers: PollNext[] = ["failed", "stop"];
      const fire = timed(() => answers.shift() ?? "again");
      const { recover } = startFailing(fire);
      await vi.advanceTimersByTimeAsync(INTERVAL);
      expect(fire).toHaveBeenCalledTimes(2);
      recover();
      await vi.advanceTimersByTimeAsync(10 * INTERVAL);
      expect(fire).toHaveBeenCalledTimes(2);
    });

    it("drops its recovery listener on stop", () => {
      const { chain, listeners } = startFailing(async () => "failed");
      expect(listeners()).toBe(1);
      chain.stop();
      expect(listeners()).toBe(0);
    });
  });
});
