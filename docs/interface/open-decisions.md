# The open decisions

## 7. Open decisions affecting this contract

This is the open-decisions list for the consumer contract — the **(open:
x)** markers elsewhere in this document point here. (Letters are
non-contiguous because they share a labelling scheme with protocol-level
decisions that do not affect this contract.)

- **(a)** Emit model — **resolved: per-leg emit.** Each matched leg is its own
  `emit_cpi!` `FillEvent` (see §1), so `event_ordinal` is the inner-instruction
  index and the PK `(slot, txn_index, signature, event_ordinal)` is frozen.
- **(f)** Price/amount wire representation — shared by events, SDK, and any
  owned REST surface's types.
- **(h)** Price-feed conditional trigger — required once any non-USD-quote
  market is listed on an aggregator.
