// `createClient` (@solana/client) always runs its own initial `setCluster`,
// which builds a single-endpoint RPC for the endpoint it is given and sends a
// `getLatestBlockhash` warm-up through it, synchronously, before returning.
// That read would pass outside the app transport — the cluster gate and the
// per-URL breakers — once per client build, and nothing depends on it: the
// app's cluster status is the gate's, not the client store's, and the app
// runtime replaces the RPC the read went through (providers.tsx). So it is
// dropped: the build runs with a `fetch` that answers locally.

// The reason the warm-up fails with, and the message the client logs that
// failure under; the app's logger drops the line carrying both.
export const WARMUP_SKIPPED = "client warm-up read skipped";
export const WARMUP_FAILED_MESSAGE = "cluster warmup failed";

// Run `build` with every `fetch` it starts synchronously rejected without
// reaching the network. Only the synchronous span is covered: `fetch` is
// restored before `build`'s caller sees the result, so nothing scheduled
// later is affected.
export function withoutWarmupRead<T>(build: () => T): T {
  const realFetch = globalThis.fetch;
  globalThis.fetch = (() =>
    Promise.reject(new Error(WARMUP_SKIPPED))) as typeof fetch;
  try {
    return build();
  } finally {
    globalThis.fetch = realFetch;
  }
}
