// cspell:word atas
"use client";

import { type Address, address } from "@solana/kit";
import { useSolanaClient, useWallet } from "@solana/react-hooks";
import { findAssociatedTokenPda } from "@solana-program/token";
import { useEffect, useSyncExternalStore } from "react";
import {
  onchainMint,
  onchainTokenProgram,
  PROGRAM_FOR_KIND,
} from "../data/currencies";
import { BALANCE_REFETCH_DELAY_MS } from "../data/timings";
import { GET_MULTIPLE_ACCOUNTS_BATCH_SIZE } from "../env";
import { useAppEvent } from "../events";
import { getErrorMessage } from "../guards";
import { createAppBackoff } from "../rpcBreaker";
import { parseTokenAccountAmount } from "../validate";

// One shared map per page load, keyed by mint string. Semantics:
//   undefined → not yet fetched / disconnected
//   null      → no associated token account
//   0n        → ATA exists but balance is zero
//   > 0n      → balance in atomic units
type MaybeBalance = bigint | null | undefined;

type Rpc = ReturnType<typeof useSolanaClient>["runtime"]["rpc"];
// The one field of a fetched account read here; null when there is no ATA.
type MaybeAccount = { data: unknown } | null;

// Balances are fetched per mint, only for the mints a mounted consumer shows:
// the swap rows ask for the pair, the picker's cells for their own rows. A
// cold load pays for two accounts, not the whole catalogue; the rest load
// when a picker opens.
const balances = new Map<string, bigint | null>();
// Mints fetched, and mints in flight, for `cacheOwner`.
const fetched = new Set<string>();
const pending = new Set<string>();
let cacheOwner: string | null = null;
// Tracks the wallet currently visible to consumers. Updated by the effect
// below on connect/disconnect/wallet-swap so the swapSucceeded delayed
// refetch can drop if the wallet has changed since the timer was scheduled
// (otherwise the stale-owner write would land into the cache for whoever's
// connected now).
let activeOwner: string | null = null;
// The error from each mint's latest failed fetch, cleared by its next
// success. Per mint, so a failed picker fetch doesn't block a swap whose
// pair balances loaded, and an unrelated success doesn't hide a pair failure.
const failed = new Map<string, string>();
// The pending retry of the failed mints, and its failure count on the app's
// backoff curve (see `scheduleRetry`).
let retryTimer: ReturnType<typeof setTimeout> | undefined;
const retryBackoff = createAppBackoff();
// The delayed swap-success refetch, scheduled once however many consumers
// hear the event (each timer would otherwise flush on its own task).
let delayedRefetch: number | undefined;
// Per-mint request sequence, so an older fetch landing after a newer one
// (a mount-time fetch overtaken by a swap-success force refetch) can't write
// a stale balance.
let sequence = 0;
const latestFor = new Map<string, number>();
// Mints requested since the last flush. Consumers mounting in one commit each
// request their own mints from their effects; flushing on a microtask merges
// them into one chunked fetch instead of a call per consumer.
const queued = new Set<string>();
let queuedFor: { rpc: Rpc; owner: string } | null = null;
const listeners = new Set<() => void>();
let version = 0;
const bump = () => {
  version++;
  for (const cb of listeners) cb();
};
const subscribe = (cb: () => void): (() => void) => {
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
  };
};
const getVersion = (): number => version;

// Wipe the cache when the owner changes, so a reconnect to a different
// wallet doesn't briefly show the prior owner's balances. A fetch still in
// flight for the prior owner drops its write (it checks `cacheOwner`).
function resetFor(owner: string | null): void {
  if (cacheOwner === owner) return;
  const hadData = fetched.size > 0 || pending.size > 0;
  balances.clear();
  fetched.clear();
  pending.clear();
  queued.clear();
  latestFor.clear();
  failed.clear();
  if (retryTimer !== undefined) clearTimeout(retryTimer);
  retryTimer = undefined;
  retryBackoff.reset();
  cacheOwner = owner;
  if (hadData) bump();
}

// Queue `mints` for `owner`. Without `force`, a mint already loaded or in
// flight is skipped; `force` fetches it again regardless (after a swap lands).
function request(
  rpc: Rpc,
  owner: string,
  mints: readonly string[],
  force = false,
): void {
  resetFor(owner);
  for (const mint of mints) {
    // A failed mint is retried even if an earlier fetch had loaded it, so a
    // failed swap-success refetch can't pin its error until a reload.
    const stale = !fetched.has(mint) || failed.has(mint);
    if (force || (stale && !pending.has(mint))) queued.add(mint);
  }
  if (queued.size === 0) return;
  const scheduled = queuedFor !== null;
  queuedFor = { rpc, owner };
  if (!scheduled) queueMicrotask(flush);
}

function flush(): void {
  const target = queuedFor;
  queuedFor = null;
  const mints = [...queued];
  queued.clear();
  if (!target || mints.length === 0 || cacheOwner !== target.owner) return;
  const requestIds = mints.map((mint) => {
    pending.add(mint);
    const seq = ++sequence;
    latestFor.set(mint, seq);
    return seq;
  });
  void fetchMints(target.rpc, target.owner, mints, requestIds);
}

// The ATA is derived from the on-chain mint (the mock demo mint on localnet,
// the real mint on mainnet) so localnet balances resolve — but results stay
// keyed by the real mint, which is what the rest of the app looks balances up
// by.
const deriveAta = async (owner: Address, mint: string): Promise<Address> => {
  const [ata] = await findAssociatedTokenPda({
    owner,
    mint: address(onchainMint(mint)),
    tokenProgram: PROGRAM_FOR_KIND[onchainTokenProgram(mint)],
  });
  return ata;
};

// Retry every failed mint once the backoff's wait is up, in one request, so
// the mints of a chunk that failed together are fetched together again. One
// timer and one failure count for the owner, not one per mint: a picker's
// whole catalogue failing must not become a call per mint. The count climbs
// with each fetch that leaves a mint failed and resets once none is, so a
// blocked endpoint sees the retries fall to one per window. A failed mint
// already in flight again is not counted: the fetch carrying it schedules the
// next retry when it settles, so an unrelated fetch settling meanwhile does not
// climb the curve a step early. The timer only re-requests while a consumer is
// mounted; with none, the next mount's own request retries the failed mints.
function scheduleRetry(rpc: Rpc, owner: string): void {
  if (failed.size === 0) {
    retryBackoff.reset();
    return;
  }
  if (retryTimer !== undefined) return;
  if ([...failed.keys()].every((mint) => pending.has(mint))) return;
  retryTimer = setTimeout(() => {
    retryTimer = undefined;
    if (cacheOwner !== owner || listeners.size === 0) return;
    request(rpc, owner, [...failed.keys()]);
  }, retryBackoff.fail());
}

function logFailure(e: unknown, size: number): void {
  const msg = getErrorMessage(e);
  // PublicNode (and likely other Cloudflare-fronted RPCs) returns 403 with
  // this exact substring when the params array exceeds their per-call cap.
  // Surface a concrete fix instead of a generic error.
  if (/blocked parameter: params\.0/i.test(msg)) {
    console.error(
      `Balance fetch failed: RPC rejected getMultipleAccounts batch of ${size} accounts. ` +
        `Lower NEXT_PUBLIC_GET_MULTIPLE_ACCOUNTS_BATCH_SIZE in your env. Raw: ${msg}`,
    );
  } else {
    console.error("Balance fetch failed:", e);
  }
}

async function fetchMints(
  rpc: Rpc,
  ownerStr: string,
  mints: string[],
  requestIds: number[],
): Promise<void> {
  // A write lands only if the owner is unchanged and no newer request for
  // that mint was issued meanwhile.
  const current = (i: number): boolean => {
    const mint = mints[i];
    return (
      cacheOwner === ownerStr &&
      mint !== undefined &&
      latestFor.get(mint) === requestIds[i]
    );
  };
  // Release a mint and record its failure, if this fetch still speaks for it.
  // A first fetch that fails leaves the mint unfetched, keeping isReady=false
  // so callers that hide on loading don't display misleading zero balances.
  // Consumers that want to surface the failure read `error`.
  const fail = (i: number, msg: string): void => {
    const mint = mints[i];
    if (mint === undefined || !current(i)) return;
    pending.delete(mint);
    failed.set(mint, msg);
  };
  const load = (i: number, account: MaybeAccount): void => {
    const mint = mints[i];
    if (mint === undefined || !current(i)) return;
    pending.delete(mint);
    failed.delete(mint);
    fetched.add(mint);
    if (!account) {
      balances.set(mint, null);
      return;
    }
    // jsonParsed gives us `data.parsed.info.tokenAmount.amount` as a
    // stringified bigint when the RPC recognized this as a token account. If
    // the shape is something else (raw binary, malformed parsed), treat as
    // zero rather than crashing the whole batch, but log so the
    // misclassification is visible.
    const amount = parseTokenAccountAmount(account.data);
    if (amount === null) {
      console.warn(
        `Balance fetch: RPC returned an account for ${mint} that wasn't a recognizable jsonParsed token account — falling back to 0n`,
      );
      balances.set(mint, 0n);
    } else {
      balances.set(mint, amount);
    }
  };
  // Chunked because many RPC providers cap getMultipleAccounts at a small
  // array size (e.g. PublicNode rejects >10 with 403). Batch size of 0 = no
  // chunking (single call).
  const size = GET_MULTIPLE_ACCOUNTS_BATCH_SIZE || mints.length;
  let atas: Address[];
  try {
    const owner = address(ownerStr);
    atas = await Promise.all(mints.map((m) => deriveAta(owner, m)));
  } catch (e) {
    // A derivation failure fails every mint, rather than leaving them
    // pending for the owner's life.
    if (cacheOwner !== ownerStr) return;
    const msg = getErrorMessage(e);
    mints.forEach((_, i) => {
      fail(i, msg);
    });
    console.error("Balance fetch failed:", e);
    bump();
    scheduleRetry(rpc, ownerStr);
    return;
  }
  const starts: number[] = [];
  for (let i = 0; i < atas.length; i += size) starts.push(i);
  // Settled per chunk: one rejected chunk fails only its own mints, and the
  // others' balances land.
  const results = await Promise.allSettled(
    starts.map((start) =>
      rpc
        .getMultipleAccounts(atas.slice(start, start + size), {
          encoding: "jsonParsed",
          commitment: "finalized",
        })
        .send(),
    ),
  );
  if (cacheOwner !== ownerStr) return;
  results.forEach((result, c) => {
    const start = starts[c] ?? 0;
    const count = Math.min(size, mints.length - start);
    const failChunk = (e: unknown): void => {
      const msg = getErrorMessage(e);
      for (let i = start; i < start + count; i++) fail(i, msg);
      logFailure(e, size);
    };
    if (result.status === "rejected") {
      failChunk(result.reason);
      return;
    }
    // An answer that is not an array (a broken or hostile endpoint) fails its
    // chunk like a rejection, rather than throwing past the loop and leaving
    // every mint after it pending for the owner's life.
    const accounts: unknown = result.value?.value;
    if (!Array.isArray(accounts) || accounts.length !== count) {
      // Index-alignment guard: a chunk's results must come back in the same
      // order and count as its ATAs, or balances would be assigned to the
      // wrong mints. Surface this distinctly so the cause can be traced.
      const got = Array.isArray(accounts) ? accounts.length : "no";
      failChunk(
        new Error(
          `RPC returned ${got} accounts for ${count} ATAs — chunked getMultipleAccounts is out of alignment`,
        ),
      );
      return;
    }
    accounts.forEach((account: MaybeAccount, k) => {
      load(start + k, account);
    });
  });
  bump();
  scheduleRetry(rpc, ownerStr);
}

// Test seam: the cache's request entry point, its listener registration and
// a read of one mint's state, for driving the module without React.
export const balancesForTest = {
  request,
  subscribe,
  state: (mint: string) => ({
    balance: balances.get(mint),
    fetched: fetched.has(mint),
    error: failed.get(mint) ?? null,
  }),
};

export type UseAllBalances = {
  // null → no ATA, 0n → empty account, > 0n → balance, undefined → loading
  balanceFor: (mint: string) => MaybeBalance;
  // True once every mint in this consumer's scope has loaded.
  isReady: boolean;
  // Non-null when the latest fetch of a mint in this consumer's scope
  // failed; cleared by that mint's next success.
  error: string | null;
};

// Wallet balances from the shared cache, fetching the mints in `scope` (the
// ones this consumer shows) on connect or wallet swap.
export function useAllBalances(scope: readonly string[]): UseAllBalances {
  const wallet = useWallet();
  const client = useSolanaClient();
  const ownerStr =
    wallet.status === "connected"
      ? wallet.session.account.address.toString()
      : null;

  // Re-render any consumer when the cache changes.
  useSyncExternalStore(subscribe, getVersion, getVersion);

  // Keyed on the joined scope rather than the array, so a caller passing an
  // inline array doesn't re-run this on every render.
  const scopeKey = scope.join(",");
  useEffect(() => {
    activeOwner = ownerStr;
    if (!ownerStr) {
      resetFor(null);
      return;
    }
    request(client.runtime.rpc, ownerStr, scopeKey ? scopeKey.split(",") : []);
  }, [ownerStr, client, scopeKey]);

  // After a swap or a vault deposit / withdraw lands, re-fetch everything
  // loaded so far — once now and once ~1.5 s later to absorb RPC propagation
  // lag between confirmation status and account state. Every mounted consumer
  // hears the event: the queue merges their immediate requests into one
  // fetch, and the delayed one is scheduled once. Snapshot `ownerStr` and
  // re-check `activeOwner` at fire time so a wallet swap between the success
  // event and the delayed refetch doesn't write the old owner's balances into
  // the new owner's cache.
  const refetchAfterTx = () => {
    const owner = ownerStr;
    if (!owner) return;
    const rpc = client.runtime.rpc;
    request(rpc, owner, [...fetched, ...scope], true);
    if (delayedRefetch !== undefined) return;
    delayedRefetch = window.setTimeout(() => {
      delayedRefetch = undefined;
      if (activeOwner === owner) request(rpc, owner, [...fetched], true);
    }, BALANCE_REFETCH_DELAY_MS);
  };
  useAppEvent("swapSucceeded", refetchAfterTx);
  useAppEvent("vaultTxSucceeded", refetchAfterTx);

  const failure =
    ownerStr === null || cacheOwner !== ownerStr
      ? undefined
      : scope.find((mint) => failed.has(mint));
  return {
    balanceFor: (mint: string): MaybeBalance =>
      ownerStr === null ? undefined : balances.get(mint),
    isReady:
      ownerStr !== null &&
      cacheOwner === ownerStr &&
      scope.every((mint) => fetched.has(mint)),
    error: failure === undefined ? null : (failed.get(failure) ?? null),
  };
}
