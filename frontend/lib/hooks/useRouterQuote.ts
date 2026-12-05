"use client";

import {
  DflowError,
  type DflowErrorKind,
  type GatedEclobLeg,
  NoRouteError,
  quoteBestRoute,
} from "@dropset/sdk";
import { useSolanaClient } from "@solana/react-hooks";
import { useEffect, useState } from "react";
import {
  MARKET_FEED_WAIT_MS,
  MIN_TOKENS_TO_FETCH,
  QUOTE_DEBOUNCE_MS,
  QUOTE_REFRESH_MS,
  RECOVERY_TOKEN_TARGET,
} from "../data/timings";
import { resolveFeeAccount } from "../dflow/feeVault";
import {
  DFLOW_QUOTE,
  markExhausted,
  projectedRemaining,
  recordResponse,
} from "../dflow/rateLimitBudget";
import { feedGatedLeg } from "../eclob/marketFeed";
import { absoluteUrl, DFLOW_QUOTE_URL, PLATFORM_FEE } from "../env";
import { parseAmountToBase } from "../format/balance";
import { getErrorMessage } from "../guards";
import { INITIAL_QUOTE, type QuoteState } from "../quote";
import { RpcPausedError } from "../rpcBreaker";
import { type PollNext, startPollChain } from "./pollChain";
import { useRetainedFeed } from "./useMarketFeed";
import { usePairMarket } from "./usePairMarket";

// The "Best route" quote: ask the SDK router to price both our own book and
// the DFlow aggregator, and report whichever wins. Replaces the app's former
// direct call to DFlow's /quote — routing, the platform-fee guard, and the
// comparison all live in `@dropset/sdk` now, so this hook is only the React
// lifecycle around it.

// Slippage flag sent to the aggregator. "auto" lets DFlow size it from current
// liquidity. The returned `slippageBps` is carried on the quote but not
// rendered.
const SLIPPAGE = "auto";

// The same poll chain as the eCLOB hook (lib/hooks/pollChain.ts): debounce on
// input change, then refresh on a cadence so the quote tracks the book (and
// the aggregator's routes) while the user just looks at the panel.
export const useRouterQuote = (
  inputMint: string,
  outputMint: string,
  inputDecimals: number,
  inputAmountDecimal: string,
  // False when the eCLOB-only route is selected — this hook stays silent.
  enabled: boolean,
  // Whether a Dropset market exists for this pair. Resolved once per pair by
  // the caller, so a pair we don't list doesn't pay market-discovery reads on
  // every tick — which is the common case on mainnet today.
  eclobAvailable: boolean,
): QuoteState => {
  const client = useSolanaClient();
  const [quote, setQuote] = useState<QuoteState>(INITIAL_QUOTE);
  // Only a pair with a market has a feed. The lookup is cached per unordered
  // pair and already answered by the caller's availability gate.
  const withBook = enabled && eclobAvailable;
  const pair = usePairMarket(inputMint, outputMint, withBook);
  const feed = useRetainedFeed(pair ? pair.market : null, withBook);

  useEffect(() => {
    if (!enabled) {
      setQuote({ ...INITIAL_QUOTE, status: "skipped" });
      return;
    }
    const controller = new AbortController();
    const rpc = client.runtime.rpc;

    const fire = async (isLive: () => boolean): Promise<PollNext> => {
      const atomic = parseAmountToBase(inputAmountDecimal, inputDecimals);
      if (
        !inputMint ||
        !outputMint ||
        inputMint === outputMint ||
        atomic === 0n
      ) {
        // Nothing useful to quote; the effect re-runs when inputs change.
        setQuote({ ...INITIAL_QUOTE, status: "skipped" });
        return "stop";
      }

      // Respect the aggregator's rate-limit budget. Dormant on a direct call —
      // DFlow's dev endpoint sends `x-ratelimit-*` but doesn't expose them via
      // CORS, so `projectedRemaining` returns null and we lean on the 429 —
      // and live behind the keyed proxy route, which forwards them. A 429
      // there may also be the proxy's own per-caller limit, which sends none.
      const projected = projectedRemaining(DFLOW_QUOTE);
      if (projected !== null && projected < MIN_TOKENS_TO_FETCH) {
        return "again";
      }

      setQuote((q) => ({
        ...q,
        status: q.hasQuote ? q.status : "loading",
        error: null,
      }));

      try {
        // Our own book is priced off the market feed: the route for this
        // direction, the bytes the feed holds and its slot estimate, so the
        // leg's only request is the chain clock's throttled `getBlockTime`
        // (lib/eclob/marketFeed.ts). The wall clock is checked against the
        // cluster, corrected on a ramp as the device drifts out of tolerance
        // (lib/eclob/chainClock.ts). A pair with no market of ours prices the
        // aggregator alone and reads neither.
        //
        // The SDK takes the leg and its clocks as one object, so that pairing
        // is structural rather than a convention this hook has to remember:
        // there is no way to price our book without naming the wall clock
        // that gates it, and no clock to supply when there is no book.
        let gatedEclob: GatedEclobLeg | null = null;
        if (eclobAvailable) {
          gatedEclob =
            pair && feed
              ? await feedGatedLeg(rpc, pair, feed, inputMint)
              : null;
          if (!isLive()) return "stop";
          // Wait for the feed's first read rather than quote the aggregator
          // alone and flip venues a beat later.
          if (!gatedEclob) return MARKET_FEED_WAIT_MS;
        }

        // Resolve the platform fee through the app's own per-mint cache rather
        // than letting the router re-derive it: handing the router the raw
        // config would cost a mint read plus an ATA read on *every* tick, and
        // a transient failure on either would fail the whole aggregator leg.
        // Cached here, it is one read the first time a to-mint is seen and
        // none after. `resolveFeeAccount` returns null when the vault is
        // missing or the check failed, which is exactly "declare no fee".
        const feeAccount = PLATFORM_FEE
          ? await resolveFeeAccount(rpc, outputMint)
          : null;
        if (!isLive()) return "stop";

        const { best, aggregator } = await quoteBestRoute(rpc, {
          amount: atomic,
          signal: controller.signal,
          eclob: gatedEclob,
          // Our own leg declares the fee on the `swap` instruction, clamped by
          // the router to the market's on-chain ceiling. Unlike DFlow's it has
          // no ATA precondition — the instruction creates the fee account — so
          // the configured rate goes in unconditionally.
          platformFeeBps: PLATFORM_FEE ? PLATFORM_FEE.bps : 0,
          aggregator: {
            quoteUrl: absoluteUrl(DFLOW_QUOTE_URL),
            inputMint,
            outputMint,
            slippageBps: SLIPPAGE,
            // Already resolved against the fee ATA above, so a mint without a
            // pre-created vault declares no fee rather than breaking the route.
            platformFee:
              PLATFORM_FEE && feeAccount
                ? { bps: PLATFORM_FEE.bps, feeAccount }
                : null,
            onResponse: (res) => recordResponse(DFLOW_QUOTE, res),
          },
        });
        if (!isLive()) return "stop";

        // Our own book can win while the aggregator is rate-limited, in which
        // case the router folds the 429 into a losing candidate and nothing
        // throws. Record it anyway, so the shared budget still reflects that
        // DFlow pushed back — the banner and the pre-fetch guard read it.
        if (kindOf(aggregator.cause) === "rateLimited") {
          markExhausted(DFLOW_QUOTE, Date.now() + RECOVERY_TOKEN_TARGET * 1000);
        }

        // Report the fee the *winning* venue will actually charge. Ours is the
        // clamped rate the quote was computed with; DFlow's is the configured
        // rate, and only when the fee was really declared (a resolved ATA) —
        // otherwise no fee is charged on that route and there is none to show.
        const platformFeeBps =
          best.venue === "dropset"
            ? best.platformFeeBps > 0
              ? best.platformFeeBps
              : null
            : PLATFORM_FEE && feeAccount
              ? PLATFORM_FEE.bps
              : null;

        setQuote({
          status: "ok",
          outAmount: best.outAmount,
          inAmount: best.inAmount,
          inputMint,
          outputMint,
          priceImpactPct: best.venue === "dflow" ? best.priceImpactPct : null,
          slippageBps: best.venue === "dflow" ? best.slippageBps : null,
          platformFeeBps,
          venue: best.venue,
          hasQuote: true,
          error: null,
        });
        return "again";
      } catch (e) {
        if (!isLive()) return "stop";
        if (e instanceof DOMException && e.name === "AbortError") return "stop";

        // A 429 from the aggregator pauses the chain for the recovery window.
        // The router folds each leg's failure into its candidates, so this is
        // reachable only when the whole call failed.
        if (isRateLimited(e)) {
          const untilMs = Date.now() + RECOVERY_TOKEN_TARGET * 1000;
          markExhausted(DFLOW_QUOTE, untilMs);
          setQuote((q) => ({ ...q, status: "rateLimited", error: null }));
          return RECOVERY_TOKEN_TARGET * 1000;
        }

        // A paused RPC endpoint keeps the last good quote on screen (the
        // live-data banner says why) and backs off.
        if (e instanceof RpcPausedError) return "failed";

        setQuote({
          ...INITIAL_QUOTE,
          status: "error",
          error: describeQuoteError(e),
        });
        // Stop the chain on a terminal rejection — an un-routable pair or an
        // amount the aggregator won't fill stays that way, and re-asking every
        // QUOTE_REFRESH_MS would burn the rate-limit budget for nothing. The
        // next input change restarts it. Anything else (a thin book, a
        // transient outage) can resolve on its own, so keep polling, backing
        // off on the curve.
        return isTerminal(e) ? "stop" : "failed";
      }
    };

    const chain = startPollChain({
      intervalMs: QUOTE_REFRESH_MS,
      initialDelayMs: QUOTE_DEBOUNCE_MS,
      fire,
    });
    return () => {
      chain.stop();
      controller.abort();
    };
  }, [
    inputMint,
    outputMint,
    inputDecimals,
    inputAmountDecimal,
    enabled,
    eclobAvailable,
    client,
    pair,
    feed,
  ]);

  return quote;
};

// The DFlow error kind behind a candidate's failure, when that's what it was.
// The kind is what decides how the polling chain should react.
const kindOf = (cause: unknown): DflowErrorKind | null =>
  cause instanceof DflowError ? cause.kind : null;

// A NoRouteError carries each leg's cause, so the aggregator's own error kind
// decides how the polling chain should react.
const aggregatorErrorKind = (e: unknown): DflowErrorKind | null =>
  e instanceof NoRouteError ? kindOf(e.aggregator.cause) : null;

const isRateLimited = (e: unknown): boolean =>
  aggregatorErrorKind(e) === "rateLimited";

// An `api` rejection is DFlow answering "no" — a pair it can't route, or a
// size it won't fill. Re-asking won't change that, so the chain stops once our
// own book is *definitively* out too (`unavailable` = no market for the pair).
//
// A `partial` or `failed` eCLOB leg deliberately keeps polling: a book too thin
// to fill the amount is transient — the maker bot re-quotes it — and that
// self-heal is the whole reason the eCLOB path polls at all. That does keep
// asking a rejecting aggregator, but at QUOTE_REFRESH_MS the cadence sits below
// the bucket's refill rate, so it can't deepen a rate limit.
const isTerminal = (e: unknown): boolean =>
  aggregatorErrorKind(e) === "api" &&
  e instanceof NoRouteError &&
  e.eclob.status === "unavailable";

// Pick one leg's wording for the panel — never the router's combined message,
// which names both venues. The aggregator's own text is preferred because the
// panel maps its "Route not found" onto a friendlier explanation, so keeping it
// intact is what makes that mapping fire; our own book's reason is the
// fallback. Naming a third-party venue in our UI isn't something a user needs,
// and the combined string reads as diagnostics rather than an explanation.
const describeQuoteError = (e: unknown): string => {
  if (e instanceof NoRouteError) {
    // Only a leg that actually errored has a diagnosis worth showing — an
    // `unavailable` leg was either never attempted or has no market, neither of
    // which explains anything to a user whose swap just didn't route.
    const failedReason = (c: { status: string; reason: string | null }) =>
      c.status === "failed" ? c.reason : null;
    return (
      failedReason(e.aggregator) ??
      failedReason(e.eclob) ??
      "No route available for this pair"
    );
  }
  return getErrorMessage(e);
};
