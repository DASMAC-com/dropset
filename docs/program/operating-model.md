# Operating model

Reader-facing notes about how a vault behaves in steady state.
Nothing here changes protocol semantics; it explains how leaders
manage drift and how depositor returns decompose.

## Rebalancing

When a vault drifts heavy on one leg (e.g. base depletes, quote
accumulates), the leader has three levers in increasing order of
cost:

1. **Do nothing — auto-rebalance.** Because sizes are
   pct-of-inventory, the next flush after a drift automatically
   makes the depleted side's quotes smaller and the accumulated
   side's larger. If quote is heavy, bids materialize larger
   (`quote_atoms × size_bps / 10000`) while asks shrink. Larger
   bids attract sellers, who dump base onto the leader, rebuilding
   the base leg. The ladder is self-correcting as long as the
   reference price is reasonable.

1. **Bump `reference_price.price`.** Shifts the whole ladder up or
   down without changing offsets or sizes. Moving the reference up
   makes bids more attractive to sellers (they get more quote per
   base) and asks less attractive to buyers — net: invites selling
   to the leader, rebuilds base. One hot-path write
   (`SetReferencePrice`), asm-cost identical to a normal price update.

1. **Reshape via `SetLiquidityProfile` with asymmetric ladders.** `bids`
   and `asks` are independent arrays — tighten one side's
   `price_offset_ppm` or grow one side's `size_bps` to skew flow more
   aggressively than the auto-rebalance alone provides. Costs a
   full `LiquidityProfile` rewrite + materialization on the next take.

For most operating regimes (1) suffices. (2) and (3) are levers for
when the leader has a directional view or specifically wants to
accelerate rebalancing past what pct-of-inventory provides on its
own.

## Passive persistence — the flip spread as the maker's fee

A level with a non-zero `flip_spread_ppm` keeps quoting without the
leader touching it. Every fill rests its proceeds on the opposite side
of the same level, `flip_spread_ppm` back across the level's own price,
so flow that runs through a level and back is served twice from one
allowance. Nothing re-quotes between those fills: the book persists
through a leader's silence for as long as the level's deadlines allow,
and the next flush folds whatever has flipped back into inventory and
re-ladders it by `size_bps`.

The flip spread is what the maker charges for that round trip, and it
accrues in the level itself rather than as a fee counter: a full cycle
leaves an ask level holding `dx / (1 − r)` base where it gave up `dx`,
and a bid level `dq × (1 + r)` quote where it gave up `dq` (both toward
zero, with `r` the spread as a fraction), so each round trip grows the
level by the captured spread — that growth is the earning. It shows up
in depositor returns the same way any spread capture does, as `L` and
VPS growth (see **APR / yield accounting**).

## APR / yield accounting

Headline vault APR is **annualized VPS growth**: pure spread accrual,
by construction independent of directional moves in the underlying
pair. A price move with no trading leaves token counts (and therefore
L and VPS) unchanged; only spread capture or adverse selection move
VPS.

| Event                           | L         | VPS / APR | Basket quote value     |
| ------------------------------- | --------- | --------- | ---------------------- |
| Underlying pair moves, no fills | unchanged | flat      | up or down (direction) |
| Leader captures spread on flow  | grows     | positive  | up                     |
| Leader adversely selected       | shrinks   | negative  | down                   |

The depositor's total quote-denominated return decomposes cleanly
into **APR (leader skill) × basket price move (directional)**; the
two are separately attributable. The protocol math is oracle-free. UIs
that want to display a quote-converted total return can layer in a
price feed for display only — no on-chain dependency. The
per-depositor form of this split — yield vs. FX PnL against a
position's stored entry basis — is in **Depositor positions and cost
basis**.

APR can go **negative** when the leader is consistently adversely
selected. That is the same metric working in both directions, and it
is the right signal for depositors deciding whether to stay or pull
their basket.

## Versus concentrated-liquidity APR

A concentrated-liquidity venue reports two APR flavors; Dropset needs
neither, which is worth stating because depositors arriving from those
venues will expect them.

- A **realized** fee APR taken from the delta of a fee-growth
  accumulator between two snapshots. Dropset's headline is the same
  delta idea on **VPS** rather than a fee counter — but VPS is
  *signed*, so it already nets adverse selection, whereas a fee
  accumulator only ever rises and books impermanent loss separately.
  Dropset's number is therefore net market-making performance, not
  gross fees, and it **auto-compounds** (spread stays in the vault),
  where a CLMM fee APR is linear until the LP manually re-collects and
  redeploys. Label the headline accordingly: it is a compounding
  figure, net of adverse selection — not a gross fee rate.
- A **forward** estimate that scales the pool headline by per-position
  multipliers (concentration, time-in-range, transfer-fee haircut).
  This **collapses here**: vault positions are homogeneous — one
  fungible pro-rata basket at one VPS — so the headline APR is already
  each depositor's APR, adjusted only by entry timing
  (`yield_since_open`). There is no range and no time-in-range, so the
  in-range-TVL denominator that makes trailing CLMM APR swing wildly
  does not exist — APR is measured against VPS, which moves only on
  fills and fee accrual, not on positions drifting in and out of a
  range.
