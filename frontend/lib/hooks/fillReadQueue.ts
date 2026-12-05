import {
  RECENT_FILLS_READ_SPACING_MS,
  RECENT_FILLS_READ_TIMEOUT_MS,
} from "../data/timings";

// The most notifications held while a read is due. Two is one second's worth
// of reads at the spacing: a burst keeps its newest and drops the rest, so the
// tape reads what just happened rather than working through a backlog.
export const FILL_READ_QUEUE_CAPACITY = 2;

export type FillReadQueue<T> = {
  // Queue an item to read, dropping the oldest held one if the queue is full.
  push: (item: T) => void;
  // Stop reading: drop the held items and the visibility listener. A read
  // already in flight finishes on its own, or ends on `signal` or its
  // timeout.
  stop: () => void;
};

export type FillReadQueueOptions = {
  // The least time between two read starts.
  spacingMs?: number;
  // The longest one read may hold the queue (see below).
  timeoutMs?: number;
  // The owner's abort (the effect's), passed on to the read in flight.
  signal?: AbortSignal;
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
 *
 * Each read gets a signal that aborts when the owner's `signal` does or once
 * the read has run `timeoutMs`, with a `TimeoutError` reason. That signal
 * also frees the queue, so a read that never settles, even one that ignores
 * its signal, holds it for `timeoutMs` at most. A timed-out item is skipped,
 * not retried. The RPC breaker counts the timeout as a network failure, so
 * recovery is paced by the app's one backoff curve. A retry would bring a
 * second curve, and it would replay a fill the newest-first queue has
 * already left behind.
 */
export function createFillReadQueue<T>(
  read: (item: T, signal: AbortSignal) => Promise<void>,
  {
    spacingMs = RECENT_FILLS_READ_SPACING_MS,
    timeoutMs = RECENT_FILLS_READ_TIMEOUT_MS,
    signal: owner,
  }: FillReadQueueOptions = {},
): FillReadQueue<T> {
  const held: T[] = [];
  let reading = false;
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let lastStart = Number.NEGATIVE_INFINITY;

  const visible = () => document.visibilityState === "visible";

  const pump = (): void => {
    if (stopped || owner?.aborted || reading || timer !== undefined) return;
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

    const control = new AbortController();
    const onOwnerAbort = () => control.abort(owner?.reason);
    if (owner?.aborted) onOwnerAbort();
    else owner?.addEventListener("abort", onOwnerAbort, { once: true });
    const deadline = setTimeout(
      () =>
        control.abort(new DOMException("fill read timed out", "TimeoutError")),
      timeoutMs,
    );
    const abandoned = new Promise<void>((resolve) => {
      if (control.signal.aborted) resolve();
      else
        control.signal.addEventListener("abort", () => resolve(), {
          once: true,
        });
    });

    // Wrapped so a `read` that throws before returning its promise still
    // releases the queue rather than leaving it reading for good.
    const settled = new Promise<void>((resolve) =>
      resolve(read(item, control.signal)),
    );
    void Promise.race([settled, abandoned])
      .catch(() => undefined)
      .finally(() => {
        clearTimeout(deadline);
        owner?.removeEventListener("abort", onOwnerAbort);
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
