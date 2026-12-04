import { RECENT_FILLS_READ_SPACING_MS } from "../data/timings";

// The most notifications held while a read is due. Two is one second's worth
// of reads at the spacing: a burst keeps its newest and drops the rest, so the
// tape reads what just happened rather than working through a backlog.
export const FILL_READ_QUEUE_CAPACITY = 2;

export type FillReadQueue<T> = {
  // Queue an item to read, dropping the oldest held one if the queue is full.
  push: (item: T) => void;
  // Stop reading: drop the held items and the visibility listener. A read
  // already in flight finishes on its own.
  stop: () => void;
};

/**
 * The trades tape's rate limit on its per-notification reads: one read at a
 * time, each started at least `spacingMs` after the one before, the newest
 * {@link FILL_READ_QUEUE_CAPACITY} items held while one is due, and nothing
 * read while the tab is hidden (held items wait for it to be shown).
 *
 * Reads run in the order their items arrived, which keeps the tape's rows
 * prepending in arrival order. A read that rejects is ignored: `read` owns
 * its own failures.
 */
export function createFillReadQueue<T>(
  read: (item: T) => Promise<void>,
  spacingMs: number = RECENT_FILLS_READ_SPACING_MS,
): FillReadQueue<T> {
  const held: T[] = [];
  let reading = false;
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let lastStart = Number.NEGATIVE_INFINITY;

  const visible = () => document.visibilityState === "visible";

  const pump = (): void => {
    if (stopped || reading || timer !== undefined) return;
    if (held.length === 0 || !visible()) return;
    const wait = lastStart + spacingMs - Date.now();
    if (wait > 0) {
      timer = setTimeout(() => {
        timer = undefined;
        pump();
      }, wait);
      return;
    }
    const item = held.shift() as T;
    reading = true;
    lastStart = Date.now();
    // Wrapped so a `read` that throws before returning its promise still
    // releases the queue rather than leaving it reading for good.
    void new Promise<void>((resolve) => resolve(read(item)))
      .catch(() => undefined)
      .finally(() => {
        reading = false;
        pump();
      });
  };

  const onVisibility = () => pump();
  document.addEventListener("visibilitychange", onVisibility);

  return {
    push: (item) => {
      if (stopped || held.includes(item)) return;
      held.push(item);
      if (held.length > FILL_READ_QUEUE_CAPACITY) held.shift();
      pump();
    },
    stop: () => {
      stopped = true;
      held.length = 0;
      if (timer !== undefined) clearTimeout(timer);
      timer = undefined;
      document.removeEventListener("visibilitychange", onVisibility);
    },
  };
}
